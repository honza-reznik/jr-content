"""Bounded SubRip transcripts normalized to UTF-8, stored privately alongside a video version."""

import logging
import re
import uuid

from django.core.files.base import ContentFile
from django.db import transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_http_methods

from . import uploads
from .downloads import can_download_version
from .models import VideoVersion
from .upload_views import _context, _json, _secure
from .uploads import UploadError

MAX_BYTES = 1024 * 1024
TIMING = re.compile(
    r"([0-9]{2,4}):([0-5][0-9]):([0-5][0-9]),([0-9]{3}) --> ([0-9]{2,4}):([0-5][0-9]):([0-5][0-9]),([0-9]{3})"
)
logger = logging.getLogger(__name__)


# Legacy single-byte encodings overlap. Accept only one plausible Czech/Western
# decoding; a short ambiguous word must not silently acquire different letters.
# Identical candidates (e.g. ASCII) are harmless. Never replace bad bytes.
_CZECH = frozenset("čďěňřšťůžČĎĚŇŘŠŤŮŽ")
_LATIN = frozenset("áäéíóöúüýÁÄÉÍÓÖÚÜÝàâæçèêëîïñôœùûÿåãõÀÂÆÇÈÊËÎÏÑÔŒÙÛŸÅÃÕß")
_PUNCTUATION = frozenset("‘’‚“”„–—…€£©®°«»")
_LEGACY_CHARACTERS = _CZECH | _LATIN | _PUNCTUATION


def decode_srt(data):
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            return data.decode("utf-16")
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        if data.startswith((b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")):
            raise UploadError("Cannot read the SRT encoding. Save the file as UTF-8 and try again.") from None
    candidates = set()
    for encoding in ("cp1250", "iso8859-2", "cp1252"):
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if any((ord(c) < 32 and c not in "\n\r\t") or 127 <= ord(c) < 160 for c in text):
            continue
        if all(ord(c) < 128 or c.isspace() or c in _LEGACY_CHARACTERS for c in text):
            candidates.add(text)
    if len(candidates) != 1:
        raise UploadError("Cannot identify the SRT encoding reliably. Save the file as UTF-8 and try again.")
    return candidates.pop()


def validate_srt(file):
    name = str(file.name).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable() and c not in '<>:"|?*').strip(" .")
    if not name.lower().endswith(".srt") or len(name) > 200:
        raise UploadError("Choose an SRT file with a valid name.")
    if file.size > MAX_BYTES:
        raise UploadError("The SRT file must be at most 1 MB.", 413)
    data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise UploadError("The SRT file must be at most 1 MB.", 413)
    decoded = decode_srt(data)
    text = decoded.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or any((ord(c) < 32 and c not in "\n\t") or 127 <= ord(c) < 160 for c in text):
        raise UploadError("The file is not valid SRT.")
    for block in re.split(r"\n(?:[ \t]*\n)+", text):
        lines = block.splitlines()
        timing = TIMING.fullmatch(lines[1]) if len(lines) >= 3 else None
        if not timing or not re.fullmatch(r"[0-9]{1,9}", lines[0]) or int(lines[0]) < 1:
            raise UploadError("The file is not valid SRT. Each cue needs a number, timestamps and text.")
        values = list(map(int, timing.groups()))
        start = ((values[0] * 60 + values[1]) * 60 + values[2]) * 1000 + values[3]
        end = ((values[4] * 60 + values[5]) * 60 + values[6]) * 1000 + values[7]
        if end <= start or not "\n".join(lines[2:]).strip():
            raise UploadError("The file is not valid SRT. Check cue times and text.")
    normalized = decoded.encode("utf-8")
    if len(normalized) > MAX_BYTES:
        raise UploadError("The converted SRT file must be at most 1 MB.", 413)
    return name, normalized


def delete_file(storage, name):
    try:
        storage.delete(name)
    except Exception:  # noqa: BLE001 - a committed replacement must remain usable
        logger.exception("Could not remove obsolete video transcript %s", name)


@_secure
@require_http_methods(["GET", "POST"])
@_json
def transcript(request, workspace_id, post_id, version_id):
    _workspace, membership, post = _context(request, workspace_id, post_id)
    versions = VideoVersion.objects.filter(
        video__platform_post__post=post,
        video__content_item__trashed_at__isnull=True,
        video__platform_post__trashed_at__isnull=True,
    )
    version = get_object_or_404(versions, pk=version_id)
    if request.method == "GET":
        if not can_download_version(membership, version.video.platform_post, version):
            raise UploadError("You cannot download this video version or its transcript.", 403)
        if not version.transcript:
            raise Http404
        with version.transcript.open("rb") as file:
            data = file.read(MAX_BYTES + 1)
        if request.GET.get("preview") == "1":
            response = JsonResponse({"text": data.decode("utf-8-sig")})
        else:
            response = HttpResponse(data, content_type="application/x-subrip; charset=utf-8")
            response["Content-Disposition"] = content_disposition_header(True, version.transcript_filename)
        response["X-Content-Type-Options"] = "nosniff"
        return response
    if not uploads.can_upload(post, membership):
        raise UploadError("You cannot change transcripts for this content.", 403)
    deleting = request.POST.get("delete") == "1"
    if not deleting:
        file = request.FILES.get("file")
        if file is None:
            raise UploadError("Choose an SRT file.")
        filename, data = validate_srt(file)
    new_key = None
    storage = version.transcript.storage
    try:
        with transaction.atomic():
            version = get_object_or_404(versions.select_for_update(of=("self",)), pk=version_id)
            old_key = version.transcript.name
            if not deleting:
                # Unique object keys make concurrent replacement and rollback safe.
                new_key = storage.save(f"jrc_video_transcripts/{version.pk}/{uuid.uuid4()}.srt", ContentFile(data))
                version.transcript = new_key
                version.transcript_filename = filename
            else:
                version.transcript = ""
                version.transcript_filename = ""
            version.save(update_fields=["transcript", "transcript_filename"])
            if old_key:
                transaction.on_commit(lambda: delete_file(storage, old_key))
    except Exception:
        if new_key:
            delete_file(storage, new_key)
        raise
    return {"filename": version.transcript_filename}
