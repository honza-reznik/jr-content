from django.urls import path

from . import carousel_views
from . import upload_views as views
from .background_uploads import background_upload
from .comment_events import comment_event
from .transcripts import transcript

app_name = "jrc_video"
_base = "workspace/<uuid:workspace_id>/content/<uuid:post_id>/video/"
urlpatterns = [
    path(_base + "background/<uuid:job_id>/<str:operation>/", background_upload, name="background_upload"),
    path(_base + "outputs/<uuid:platform_post_id>/items/", carousel_views.action, name="items_action"),
    path(_base + "outputs/<uuid:platform_post_id>/zip/", carousel_views.download_zip, name="items_zip"),
    path(_base + "images/<uuid:version_id>/file/", carousel_views.image_file, name="image_file"),
    path(_base + "images/<uuid:version_id>/comments/", carousel_views.image_comment, name="image_comment"),
    path(_base + "versions/<uuid:version_id>/poster/", views.version_poster, name="version_poster"),
    path(_base + "versions/<uuid:version_id>/transcript/", transcript, name="transcript"),
    path("video/comment-events/", comment_event, name="comment_event"),
    path(_base + "start/", views.start, name="upload_start"),
    path(_base + "status/", views.status, name="upload_status"),
    path(_base + "versions/<uuid:version_id>/download/", views.version_download, name="version_download"),
    path(_base + "versions/<uuid:version_id>/resume/", views.resume, name="upload_resume"),
    path(_base + "versions/<uuid:version_id>/part/", views.part, name="upload_part"),
    path(_base + "versions/<uuid:version_id>/complete/", views.complete, name="upload_complete"),
    path(_base + "versions/<uuid:version_id>/abort/", views.abort, name="upload_abort"),
    path(_base + "versions/<uuid:version_id>/final/", views.final, name="video_final"),
    path(_base + "versions/<uuid:version_id>/action/", views.version_action, name="version_action"),
    path(_base + "versions/<uuid:version_id>/duplicate/", views.duplicate, name="version_duplicate"),
    path(_base + "channels/<uuid:platform_post_id>/final/download/", views.final_download, name="final_download"),
]
