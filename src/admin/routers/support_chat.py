from __future__ import annotations

import hashlib
import logging
import re
import secrets
import uuid
import warnings
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update

from src.admin.auth import SESSION_KEY
from src.admin.services.push import send_push
from src.db.models.support_chat import (
    SupportChatAttachment,
    SupportChatConversation,
    SupportChatCustomer,
    SupportChatMessage,
)
from src.db.session import AsyncSessionLocal

logger = logging.getLogger(__name__)
router = APIRouter(tags=["support-chat"])
templates = Jinja2Templates(directory="src/admin/templates")

COOKIE_NAME = "gv_support_chat"
TOKEN_TTL_DAYS = 90
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_ALBUM_BYTES = 50 * 1024 * 1024
MAX_IMAGES_PER_MESSAGE = 10
MAX_MESSAGE_LENGTH = 4000
MEDIA_ROOT = Path("/app/data/support-chat")


class StartPayload(BaseModel):
    first_name: str = Field(min_length=2, max_length=80)
    last_name: str = Field(min_length=2, max_length=100)
    phone: str = Field(min_length=10, max_length=32)


class EditMessagePayload(BaseModel):
    body: str = Field(max_length=MAX_MESSAGE_LENGTH)


class MarkReadPayload(BaseModel):
    message_ids: list[int] = Field(default_factory=list)


def _now():
    return datetime.now(timezone.utc)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalize_phone(value: str) -> str:
    table = str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
        "01234567890123456789",
    )
    digits = re.sub(r"\D", "", value.translate(table))

    if digits.startswith("0098"):
        digits = "0" + digits[4:]
    elif digits.startswith("98") and len(digits) == 12:
        digits = "0" + digits[2:]
    elif digits.startswith("9") and len(digits) == 10:
        digits = "0" + digits

    if not re.fullmatch(r"09\d{9}", digits):
        raise HTTPException(422, "شماره موبایل معتبر وارد کنید.")

    return "+98" + digits[1:]


def _same_origin(request: Request):
    origin = request.headers.get("origin")
    if origin:
        origin_host = urlsplit(origin).netloc.lower()
        request_host = request.headers.get("host", "").lower()
        if not origin_host or origin_host != request_host:
            raise HTTPException(403, "درخواست غیرمجاز است.")


def _require_admin(request: Request):
    if not request.session.get(SESSION_KEY):
        raise HTTPException(401, "ابتدا وارد پنل مدیریت شوید.")


async def _visitor_session(request: Request, db):
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(401, "نشست چت پیدا نشد.")

    conversation = await db.scalar(
        select(SupportChatConversation).where(
            SupportChatConversation.visitor_token_hash == _token_hash(token),
            SupportChatConversation.visitor_token_expires_at > _now(),
        )
    )
    if conversation is None:
        raise HTTPException(401, "نشست چت منقضی شده است.")

    customer = await db.get(SupportChatCustomer, conversation.customer_id)
    if customer is None:
        raise HTTPException(401, "اطلاعات مشتری پیدا نشد.")
    if customer.is_blocked:
        raise HTTPException(403, "دسترسی این حساب محدود شده است.")

    customer.last_seen_at = _now()
    return conversation, customer


def _conversation_payload(conversation, customer):
    return {
        "conversation_id": conversation.id,
        "status": conversation.status,
        "first_name": customer.first_name,
        "last_name": customer.last_name,
        "phone": customer.phone,
    }


def _message_payload(message):
    images = []

    for attachment in getattr(message, "attachments", []) or []:
        images.append({
            "id": attachment.id,
            "url": f"/api/support-chat/media/{message.id}/{attachment.id}",
            "mime": attachment.attachment_mime,
            "size": attachment.attachment_size,
            "order": attachment.sort_order,
        })

    # سازگاری با پیام‌های تصویری قدیمی
    if not images and message.attachment_path:
        images.append({
            "id": None,
            "url": f"/api/support-chat/media/{message.id}",
            "mime": message.attachment_mime,
            "size": message.attachment_size,
            "order": 0,
        })

    return {
        "id": message.id,
        "sender": message.sender_type,
        "type": message.message_type,
        "body": message.body,
        "images": images,
        "image_url": images[0]["url"] if images else None,
        "created_at": message.created_at.isoformat() if message.created_at else None,
        "delivered_at": message.delivered_at.isoformat() if message.delivered_at else None,
        "read_at": message.read_at.isoformat() if message.read_at else None,
        "edited_at": message.edited_at.isoformat() if message.edited_at else None,
        "edited": message.edited_at is not None,
    }




async def _save_image(upload, conversation_id: int, max_bytes=MAX_UPLOAD_BYTES):
    if upload is None:
        return None, None, None

    content = await upload.read(max_bytes + 1)
    if not content:
        raise HTTPException(400, "فایل تصویر خالی است.")
    if len(content) > max_bytes:
        raise HTTPException(413, "حجم مجموع تصاویر نباید بیشتر از ۵۰ مگابایت باشد.")

    original_size = len(content)

    valid_signature = (
        content.startswith(b"\xff\xd8\xff")
        or content.startswith(b"\x89PNG\r\n\x1a\n")
        or (
            len(content) >= 12
            and content[:4] == b"RIFF"
            and content[8:12] == b"WEBP"
        )
    )
    if not valid_signature:
        raise HTTPException(415, "فقط تصاویر JPG، PNG و WEBP پذیرفته می‌شوند.")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as source:
                if source.format not in {"JPEG", "MPO", "PNG", "WEBP"}:
                    raise HTTPException(415, "فقط تصاویر JPG، PNG و WEBP پذیرفته می‌شوند.")

                image = ImageOps.exif_transpose(source)
                image.load()
                has_alpha = "A" in image.getbands() or "transparency" in image.info
                image = image.convert("RGBA" if has_alpha else "RGB")
                image.thumbnail((1920, 1920), Image.Resampling.LANCZOS)

                output = BytesIO()
                image.save(output, format="WEBP", quality=88, method=6)
                content = output.getvalue()
                image.close()

    except HTTPException:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        logger.warning("support_chat_image_conversion_failed", exc_info=True)
        raise HTTPException(
            415, "تصویر معتبر نیست یا امکان تبدیل آن وجود ندارد."
        ) from exc

    if not content:
        raise HTTPException(415, "تبدیل تصویر ناموفق بود.")

    relative = f"{conversation_id}/{uuid.uuid4().hex}.webp"
    destination = MEDIA_ROOT / relative

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    except OSError:
        logger.exception("support_chat_image_storage_failed")
        raise HTTPException(500, "ذخیره تصویر با خطا روبه‌رو شد.")

    return relative, "image/webp", len(content), original_size


async def _notify_admin(customer, message):
    preview = (
        "یک تصویر جدید ارسال کرد."
        if message.message_type == "image"
        else (message.body or "پیام جدید").replace("\n", " ")[:110]
    )
    try:
        async with AsyncSessionLocal() as session:
            await send_push(
                session,
                title=f"پیام جدید از {customer.first_name} {customer.last_name}",
                body=preview,
                url="/admin/support-chat/",
            )
    except Exception:
        logger.exception("support_chat_admin_push_failed")




@router.get("/support-chat/", include_in_schema=False)
async def support_chat_page(request: Request):
    return templates.TemplateResponse(
        "public/support_chat.html",
        {"request": request},
    )


@router.get("/api/support-chat/session")
async def customer_chat_session(request: Request):
    async with AsyncSessionLocal() as db:
        conversation, customer = await _visitor_session(request, db)
        return _conversation_payload(conversation, customer)


@router.post("/api/support-chat/start")
async def customer_chat_start(
    request: Request,
    payload: StartPayload,
):
    _same_origin(request)

    first_name = payload.first_name.strip()
    last_name = payload.last_name.strip()

    if len(first_name) < 2 or len(last_name) < 2:
        raise HTTPException(422, "نام و نام خانوادگی را کامل وارد کنید.")

    phone_normalized = _normalize_phone(payload.phone)

    async with AsyncSessionLocal() as db:
        # Reuse a valid session only when it belongs to the submitted phone.
        if request.cookies.get(COOKIE_NAME):
            try:
                current_conversation, current_customer = await _visitor_session(
                    request, db
                )
                if current_customer.phone_normalized == phone_normalized:
                    if current_conversation.status != "open":
                        current_conversation.status = "open"
                        await db.commit()
                    return _conversation_payload(
                        current_conversation, current_customer
                    )
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise

        customer = await db.scalar(
            select(SupportChatCustomer)
            .where(SupportChatCustomer.phone_normalized == phone_normalized)
            .order_by(SupportChatCustomer.id)
        )

        if customer is not None and customer.is_blocked:
            raise HTTPException(403, "امکان شروع گفتگو وجود ندارد.")

        if customer is None:
            customer = SupportChatCustomer(
                first_name=first_name,
                last_name=last_name,
                phone=payload.phone.strip(),
                phone_normalized=phone_normalized,
            )
            db.add(customer)
            await db.flush()

        # Select the most recently created conversation for this customer.
        conversation = await db.scalar(
            select(SupportChatConversation)
            .where(SupportChatConversation.customer_id == customer.id)
            .order_by(SupportChatConversation.id.desc())
            .limit(1)
        )

        token = secrets.token_urlsafe(32)
        now = _now()

        if conversation is None:
            conversation = SupportChatConversation(
                customer_id=customer.id,
                status="open",
                last_message_at=now,
            )
            db.add(conversation)
            await db.flush()
        else:
            # Reopen the existing conversation instead of creating a duplicate.
            conversation.status = "open"

        # Refresh the visitor access token on the reused conversation.
        conversation.visitor_token_hash = _token_hash(token)
        conversation.visitor_token_expires_at = (
            now + timedelta(days=TOKEN_TTL_DAYS)
        )
        customer.last_seen_at = now

        await db.commit()

        response = JSONResponse({
            **_conversation_payload(conversation, customer),
            "welcome": (
                "سلام، به خانواده گرین ویتا خوش اومدی! 🌿\\n"
                "گیاهت این روزها حالش خوب نیست؟ برگ‌هاش زرد شده، "
                "رشدش متوقف شده یا با آفت و بیماری درگیره؟\\n"
                "نگران نباش، ما اینجاییم تا کمکت کنیم. 💚\\n"
                "مشکلت رو بنویس یا از گیاهت عکس بفرست "
                "تا کارشناسان گرین ویتا راهنماییت کنن. 🌱"
            ),
        })
        response.set_cookie(
            key=COOKIE_NAME,
            value=token,
            max_age=TOKEN_TTL_DAYS * 86400,
            httponly=True,
            secure=True,
            samesite="lax",
            path="/",
        )
        return response


async def _create_message(
    db, conversation, sender_type, body, upload=None, uploads=None
):
    body = (body or "").strip()
    image_uploads = list(uploads or [])

    if upload is not None:
        image_uploads.insert(0, upload)

    if len(body) > MAX_MESSAGE_LENGTH:
        raise HTTPException(422, "متن پیام بیش از حد طولانی است.")
    if not body and not image_uploads:
        raise HTTPException(400, "متن پیام یا تصویر لازم است.")
    if conversation.status != "open":
        raise HTTPException(409, "این گفتگو بسته شده است.")
    if len(image_uploads) > MAX_IMAGES_PER_MESSAGE:
        raise HTTPException(413, "حداکثر ۱۰ تصویر در هر پیام مجاز است.")

    saved_paths = []
    saved_images = []
    total_original_size = 0

    try:
        for image_upload in image_uploads:
            remaining = MAX_ALBUM_BYTES - total_original_size
            path, mime, size, original_size = await _save_image(
                image_upload,
                conversation.id,
                max_bytes=min(MAX_UPLOAD_BYTES, remaining),
            )
            saved_paths.append(path)
            saved_images.append((path, mime, size))
            total_original_size += original_size

        message = SupportChatMessage(
            conversation_id=conversation.id,
            sender_type=sender_type,
            message_type="image" if saved_images else "text",
            body=body or None,
            attachment_path=None,
            attachment_mime=None,
            attachment_size=None,
        )

        for order, (path, mime, size) in enumerate(saved_images):
            message.attachments.append(
                SupportChatAttachment(
                    attachment_path=path,
                    attachment_mime=mime,
                    attachment_size=size,
                    sort_order=order,
                )
            )

        db.add(message)
        conversation.last_message_at = _now()

        if sender_type == "customer":
            conversation.admin_unread_count += 1
        else:
            conversation.customer_unread_count += 1

        await db.flush()
        await db.commit()
        await db.refresh(message)
        return message

    except Exception:
        await db.rollback()
        for path in saved_paths:
            (MEDIA_ROOT / path).unlink(missing_ok=True)
        raise



@router.post("/api/support-chat/messages")
async def customer_send_message(
    request: Request,
    body: str = Form(default=""),
    image: UploadFile | None = File(default=None),
    images: list[UploadFile] = File(default=[]),
):
    _same_origin(request)

    async with AsyncSessionLocal() as db:
        conversation, customer = await _visitor_session(request, db)

        message = await _create_message(
            db,
            conversation,
            "customer",
            body,
            image,
            uploads=images,
        )

        result = _message_payload(message)

    await _notify_admin(customer, message)
    return {"message": result}


@router.get("/api/support-chat/messages")
async def customer_chat_messages(
    request: Request,
    after_id: int = 0,
):
    async with AsyncSessionLocal() as db:
        conversation, _customer = await _visitor_session(request, db)

        query = select(SupportChatMessage).where(
            SupportChatMessage.conversation_id == conversation.id
        )

        if after_id > 0:
            query = (
                query.where(SupportChatMessage.id > after_id)
                .order_by(SupportChatMessage.id.asc())
                .limit(100)
            )
        else:
            query = query.order_by(
                SupportChatMessage.id.desc()
            ).limit(100)

        result = await db.execute(query)
        messages = list(result.scalars().all())
        if after_id == 0:
            messages.reverse()

        # A message is delivered when it is returned to the recipient.
        now = _now()
        for message in messages:
            if message.sender_type == "admin" and message.delivered_at is None:
                message.delivered_at = now

        receipt_result = await db.execute(
            select(SupportChatMessage)
            .where(
                SupportChatMessage.conversation_id == conversation.id,
                SupportChatMessage.sender_type == "customer",
            )
            .order_by(SupportChatMessage.id.desc())
            .limit(200)
        )
        own_messages = list(reversed(receipt_result.scalars().all()))

        await db.commit()

        return {
            "conversation_id": conversation.id,
            "messages": [_message_payload(message) for message in messages],
            "receipts": [_message_payload(message) for message in own_messages],
        }


@router.post("/api/support-chat/messages/read")
async def customer_mark_messages_read(
    request: Request,
    payload: MarkReadPayload,
):
    _same_origin(request)

    if len(payload.message_ids) > 200:
        raise HTTPException(422, "تعداد پیام‌ها بیش از حد مجاز است.")

    async with AsyncSessionLocal() as db:
        conversation, _customer = await _visitor_session(request, db)
        ids = list(set(payload.message_ids))

        if ids:
            now = _now()
            await db.execute(
                update(SupportChatMessage)
                .where(
                    SupportChatMessage.id.in_(ids),
                    SupportChatMessage.conversation_id == conversation.id,
                    SupportChatMessage.sender_type == "admin",
                    SupportChatMessage.read_at.is_(None),
                )
                .values(
                    read_at=now,
                    delivered_at=func.coalesce(
                        SupportChatMessage.delivered_at, now
                    ),
                )
            )

        unread = await db.scalar(
            select(func.count())
            .select_from(SupportChatMessage)
            .where(
                SupportChatMessage.conversation_id == conversation.id,
                SupportChatMessage.sender_type == "admin",
                SupportChatMessage.read_at.is_(None),
            )
        )
        conversation.customer_unread_count = int(unread or 0)
        await db.commit()

        return {"ok": True, "unread": int(unread or 0)}


@router.post("/api/support-chat/messages/{message_id}/edit")
async def customer_edit_message(
    message_id: int,
    request: Request,
    payload: EditMessagePayload,
):
    _same_origin(request)
    body = payload.body.strip()

    if len(body) > MAX_MESSAGE_LENGTH:
        raise HTTPException(422, "متن پیام بیش از حد طولانی است.")

    async with AsyncSessionLocal() as db:
        conversation, _customer = await _visitor_session(request, db)

        message = await db.scalar(
            select(SupportChatMessage).where(
                SupportChatMessage.id == message_id,
                SupportChatMessage.conversation_id == conversation.id,
                SupportChatMessage.sender_type == "customer",
            )
        )
        if message is None:
            raise HTTPException(404, "پیام پیدا نشد یا متعلق به شما نیست.")

        if not body and message.message_type != "image":
            raise HTTPException(422, "متن پیام نمی‌تواند خالی باشد.")

        message.body = body or None
        message.edited_at = _now()
        await db.commit()
        await db.refresh(message)

        return {"message": _message_payload(message)}




async def _support_chat_media_response(
    message_id: int,
    request: Request,
    attachment_id: int | None = None,
    download: bool = False,
):
    async with AsyncSessionLocal() as db:
        message = await db.get(SupportChatMessage, message_id)

        if message is None or message.message_type != "image":
            raise HTTPException(404, "تصویر پیدا نشد.")

        if not request.session.get(SESSION_KEY):
            conversation, _customer = await _visitor_session(request, db)
            if conversation.id != message.conversation_id:
                raise HTTPException(404, "تصویر پیدا نشد.")

        if attachment_id is not None:
            attachment = await db.scalar(
                select(SupportChatAttachment).where(
                    SupportChatAttachment.id == attachment_id,
                    SupportChatAttachment.message_id == message_id,
                )
            )
            if attachment is None:
                raise HTTPException(404, "تصویر پیدا نشد.")
            relative_path = attachment.attachment_path
            mime = attachment.attachment_mime
            file_id = attachment.id

        elif message.attachment_path:
            relative_path = message.attachment_path
            mime = message.attachment_mime
            file_id = message.id

        else:
            attachment = await db.scalar(
                select(SupportChatAttachment)
                .where(SupportChatAttachment.message_id == message_id)
                .order_by(SupportChatAttachment.sort_order)
                .limit(1)
            )
            if attachment is None:
                raise HTTPException(404, "تصویر پیدا نشد.")
            relative_path = attachment.attachment_path
            mime = attachment.attachment_mime
            file_id = attachment.id

        root = MEDIA_ROOT.resolve()
        path = (root / relative_path).resolve()

        if root not in path.parents or not path.is_file():
            raise HTTPException(404, "فایل تصویر پیدا نشد.")

        suffix = Path(relative_path).suffix.lower()
        return FileResponse(
            path,
            media_type=mime or "application/octet-stream",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Disposition": (
                    f"attachment; filename=green-vita-chat-{file_id}{suffix}"
                    if download else "inline"
                ),
            },
        )


@router.get("/api/support-chat/media/{message_id}")
async def support_chat_media(
    message_id: int,
    request: Request,
    download: bool = False,
):
    return await _support_chat_media_response(
        message_id, request, download=download
    )


@router.get("/api/support-chat/media/{message_id}/{attachment_id}")
async def support_chat_attachment_media(
    message_id: int,
    attachment_id: int,
    request: Request,
    download: bool = False,
):
    return await _support_chat_media_response(
        message_id,
        request,
        attachment_id=attachment_id,
        download=download,
    )


@router.get("/admin/support-chat/", include_in_schema=False)
async def admin_support_chat_page(request: Request):
    if not request.session.get(SESSION_KEY):
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/login", status_code=303)

    return templates.TemplateResponse(
        "support_chat_admin.html",
        {"request": request},
    )


@router.get("/api/admin/support-chat/conversations")
async def admin_chat_conversations(
    request: Request,
    status: str = "open",
    search: str = "",
):
    _require_admin(request)

    async with AsyncSessionLocal() as db:
        last_body = (
            select(SupportChatMessage.body)
            .where(
                SupportChatMessage.conversation_id
                == SupportChatConversation.id
            )
            .order_by(SupportChatMessage.id.desc())
            .limit(1)
            .scalar_subquery()
        )

        last_type = (
            select(SupportChatMessage.message_type)
            .where(
                SupportChatMessage.conversation_id
                == SupportChatConversation.id
            )
            .order_by(SupportChatMessage.id.desc())
            .limit(1)
            .scalar_subquery()
        )

        query = (
            select(
                SupportChatConversation,
                SupportChatCustomer,
                last_body,
                last_type,
            )
            .join(
                SupportChatCustomer,
                SupportChatCustomer.id == SupportChatConversation.customer_id,
            )
        )

        if status in ("open", "closed"):
            query = query.where(SupportChatConversation.status == status)

        search = search.strip()
        if search:
            pattern = f"%{search}%"
            query = query.where(
                SupportChatCustomer.first_name.ilike(pattern)
                | SupportChatCustomer.last_name.ilike(pattern)
                | SupportChatCustomer.phone.ilike(pattern)
            )

        query = query.order_by(
            SupportChatConversation.last_message_at.desc().nullslast(),
            SupportChatConversation.id.desc(),
        ).limit(100)

        rows = (await db.execute(query)).all()

        conversations = []
        for conversation, customer, last_body_value, last_type_value in rows:
            conversations.append({
                "id": conversation.id,
                "customer_id": customer.id,
                "first_name": customer.first_name,
                "last_name": customer.last_name,
                "phone": customer.phone,
                "status": conversation.status,
                "admin_unread_count": conversation.admin_unread_count,
                "customer_unread_count": conversation.customer_unread_count,
                "last_message": (
                    "تصویر ارسال شده است"
                    if last_type_value == "image"
                    else (last_body_value or "")
                ),
                "last_message_at": (
                    conversation.last_message_at.isoformat()
                    if conversation.last_message_at else None
                ),
            })

        unread_total = await db.scalar(
            select(func.coalesce(func.sum(
                SupportChatConversation.admin_unread_count
            ), 0)).where(SupportChatConversation.status == "open")
        )

        return {
            "conversations": conversations,
            "unread_total": int(unread_total or 0),
        }


@router.get("/api/admin/support-chat/conversations/{conversation_id}/messages")
async def admin_chat_messages(conversation_id: int, request: Request):
    _require_admin(request)

    async with AsyncSessionLocal() as db:
        conversation = await db.get(SupportChatConversation, conversation_id)
        if conversation is None:
            raise HTTPException(404, "گفتگو پیدا نشد.")

        result = await db.execute(
            select(SupportChatMessage)
            .where(SupportChatMessage.conversation_id == conversation_id)
            .order_by(SupportChatMessage.id.desc())
            .limit(200)
        )
        messages = list(reversed(result.scalars().all()))

        # Customer messages are delivered when fetched by the admin interface.
        now = _now()
        for message in messages:
            if message.sender_type == "customer" and message.delivered_at is None:
                message.delivered_at = now

        unread = await db.scalar(
            select(func.count())
            .select_from(SupportChatMessage)
            .where(
                SupportChatMessage.conversation_id == conversation_id,
                SupportChatMessage.sender_type == "customer",
                SupportChatMessage.read_at.is_(None),
            )
        )
        conversation.admin_unread_count = int(unread or 0)
        await db.commit()

        return {
            "conversation_id": conversation_id,
            "status": conversation.status,
            "messages": [_message_payload(message) for message in messages],
        }


@router.post("/api/admin/support-chat/conversations/{conversation_id}/messages/read")
async def admin_mark_messages_read(
    conversation_id: int,
    request: Request,
    payload: MarkReadPayload,
):
    _require_admin(request)
    _same_origin(request)

    if len(payload.message_ids) > 200:
        raise HTTPException(422, "تعداد پیام‌ها بیش از حد مجاز است.")

    async with AsyncSessionLocal() as db:
        conversation = await db.get(
            SupportChatConversation, conversation_id
        )
        if conversation is None:
            raise HTTPException(404, "گفتگو پیدا نشد.")

        ids = list(set(payload.message_ids))

        if ids:
            now = _now()
            await db.execute(
                update(SupportChatMessage)
                .where(
                    SupportChatMessage.id.in_(ids),
                    SupportChatMessage.conversation_id == conversation_id,
                    SupportChatMessage.sender_type == "customer",
                    SupportChatMessage.read_at.is_(None),
                )
                .values(
                    read_at=now,
                    delivered_at=func.coalesce(
                        SupportChatMessage.delivered_at, now
                    ),
                )
            )

        unread = await db.scalar(
            select(func.count())
            .select_from(SupportChatMessage)
            .where(
                SupportChatMessage.conversation_id == conversation_id,
                SupportChatMessage.sender_type == "customer",
                SupportChatMessage.read_at.is_(None),
            )
        )
        conversation.admin_unread_count = int(unread or 0)
        await db.commit()

        return {"ok": True, "unread": int(unread or 0)}


@router.post("/api/admin/support-chat/conversations/{conversation_id}/messages/{message_id}/edit")
async def admin_edit_message(
    conversation_id: int,
    message_id: int,
    request: Request,
    payload: EditMessagePayload,
):
    _require_admin(request)
    _same_origin(request)
    body = payload.body.strip()

    if len(body) > MAX_MESSAGE_LENGTH:
        raise HTTPException(422, "متن پیام بیش از حد طولانی است.")

    async with AsyncSessionLocal() as db:
        message = await db.scalar(
            select(SupportChatMessage).where(
                SupportChatMessage.id == message_id,
                SupportChatMessage.conversation_id == conversation_id,
                SupportChatMessage.sender_type == "admin",
            )
        )
        if message is None:
            raise HTTPException(404, "پیام پیدا نشد یا متعلق به ادمین نیست.")

        if not body and message.message_type != "image":
            raise HTTPException(422, "متن پیام نمی‌تواند خالی باشد.")

        message.body = body or None
        message.edited_at = _now()
        await db.commit()
        await db.refresh(message)

        return {"message": _message_payload(message)}




@router.post("/api/admin/support-chat/conversations/{conversation_id}/messages")
async def admin_send_message(
    conversation_id: int,
    request: Request,
    body: str = Form(default=""),
    image: UploadFile | None = File(default=None),
    images: list[UploadFile] = File(default=[]),
):
    _require_admin(request)
    _same_origin(request)

    async with AsyncSessionLocal() as db:
        conversation = await db.get(
            SupportChatConversation,
            conversation_id,
        )
        if conversation is None:
            raise HTTPException(404, "گفتگو پیدا نشد.")

        message = await _create_message(
            db,
            conversation,
            "admin",
            body,
            image,
            uploads=images,
        )

        result = _message_payload(message)

    return {"message": result}


class ConversationStatusPayload(BaseModel):
    status: str


@router.post("/api/admin/support-chat/conversations/{conversation_id}/status")
async def admin_update_conversation_status(
    conversation_id: int,
    request: Request,
    payload: ConversationStatusPayload,
):
    _require_admin(request)

    if payload.status not in ("open", "closed"):
        raise HTTPException(422, "وضعیت گفتگو معتبر نیست.")

    async with AsyncSessionLocal() as db:
        conversation = await db.get(
            SupportChatConversation,
            conversation_id,
        )
        if conversation is None:
            raise HTTPException(404, "گفتگو پیدا نشد.")

        conversation.status = payload.status
        await db.commit()

        return {
            "conversation_id": conversation.id,
            "status": conversation.status,
        }
