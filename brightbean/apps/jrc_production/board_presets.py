"""Saved filters and card properties for the Content board."""

from urllib.parse import urlencode
from uuid import UUID

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.composer.models import ContentCategory, Post
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

from .models import BoardPreset, PipelineStage

PROPERTIES = {
    "thumbnail": "Thumbnail",
    "channels": "Channels and formats",
    "publication_date": "Publication date",
    "category": "Category",
    "author": "Author",
    "item_count": "Content item count",
    "approval": "Approval status",
    "comments": "Comments",
    "shotlist": "Shotlist progress",
}
DEFAULT_PROPERTIES = tuple(key for key in PROPERTIES if key not in {"category", "author"})
BUILTIN_VIEW = "board"


class BoardFilters(forms.Form):
    channel = forms.ChoiceField(required=False, error_messages={"invalid_choice": "Choose a channel of this client."})
    category = forms.ChoiceField(required=False, label="Category")
    stage = forms.ChoiceField(required=False, label="Stage", choices=[("", "All stages"), *PipelineStage.choices])
    author = forms.ChoiceField(required=False, label="Author")
    date_from = forms.DateField(
        required=False,
        label="From",
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    date_to = forms.DateField(
        required=False,
        label="To",
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    only_mine = forms.BooleanField(required=False, label="Only mine")
    q = forms.CharField(required=False, max_length=200)
    title = forms.CharField(required=False, max_length=200)

    def __init__(self, data, *, workspace_id, stored=None):
        channels = list(
            SocialAccount.objects.filter(workspace_id=workspace_id, jrc_channel__isnull=False)
            .select_related("jrc_channel")
            .order_by("account_name", "id")
        )
        categories = ContentCategory.objects.filter(workspace_id=workspace_id).values_list("pk", "name")
        authors = User.objects.filter(pk__in=Post.objects.filter(workspace_id=workspace_id).values("author_id"))
        choices = {
            "channel": [
                ("", "All channels"),
                ("none", "No channel"),
                *((str(c.pk), c.jrc_channel.display_name or c.account_name) for c in channels),
            ],
            "category": [("", "All categories"), *((str(pk), name) for pk, name in categories)],
            "author": [("", "All authors"), *((str(u.pk), u.display_name) for u in authors.order_by("name", "pk"))],
        }
        # A saved reference can disappear when content, an author or a channel is removed.
        stored = dict(stored or {})
        for key, options in choices.items():
            if stored.get(key) not in dict(options):
                stored.pop(key, None)
        values = {key: data.get(key, stored.get(key, "")) for key in self.base_fields}
        values["only_mine"] = str(values["only_mine"]).lower() in ("1", "on", "true")
        for key in ("q", "title"):
            values[key] = values[key].strip()[:200]
        super().__init__(values)
        self.channels = channels
        for key, options in choices.items():
            self.fields[key].choices = options

    def clean(self):
        data = super().clean()
        start, end = data.get("date_from"), data.get("date_to")
        if start and end and start > end:
            raise ValidationError("The end date must be on or after the start date.")
        return data

    def as_params(self):
        values = self.cleaned_data.copy()
        for key in ("date_from", "date_to"):
            if values[key]:
                values[key] = values[key].isoformat()
        if values["only_mine"]:
            values["only_mine"] = "1"
        return {key: value for key, value in values.items() if value}


def parse_properties(value):
    names = set(value.split(",")) if value else set()
    if not names.issubset(PROPERTIES):
        raise ValidationError("Choose valid card properties.")
    return [key for key in PROPERTIES if key in names]


def board_url(workspace_id, view=""):
    params = {"client": str(workspace_id)}
    if view:
        params["view"] = str(view)
    return reverse("jrc_production:board") + "?" + urlencode(params)


def visible_presets(membership):
    return BoardPreset.objects.filter(workspace_id=membership.workspace_id).filter(
        Q(owner__isnull=True) | Q(owner_id=membership.user_id)
    )


def preset_for_key(queryset, key):
    try:
        preset_id = UUID(key)
    except ValueError as exc:
        raise Http404 from exc
    return get_object_or_404(queryset, pk=preset_id)


def board_preferences(request, membership):
    workspace_id = membership.workspace_id if membership else None
    presets = list(visible_presets(membership)) if membership else []
    shared_default = next((p for p in presets if p.is_default and p.owner_id is None), None)
    personal_default = next((p for p in presets if p.is_default and p.owner_id is not None), None)
    key = request.GET.get("view", "")
    active = None
    if key and key != BUILTIN_VIEW:
        active = next((p for p in presets if str(p.pk) == key), None)
        if active is None:
            raise Http404
    elif not key:
        active = personal_default or shared_default

    stored = active.filters if active and request.GET.get("filters") != "1" else None
    form = BoardFilters(request.GET, workspace_id=workspace_id, stored=stored)
    if not form.is_valid():
        raise ValidationError([message for errors in form.errors.values() for message in errors])
    properties = active.properties if active else DEFAULT_PROPERTIES
    if "properties" in request.GET:
        properties = parse_properties(request.GET["properties"])

    return {
        "board_filter_form": form,
        "board_properties": [(key, label, key in properties) for key, label in PROPERTIES.items()],
        "visible_properties": " ".join(properties),
        "board_presets": presets,
        "active_preset": active,
        "default_preset": personal_default or shared_default,
        "board_view_key": str(active.pk) if active else BUILTIN_VIEW,
        "can_save_board_view": bool(membership and membership.workspace_role != "viewer"),
        "advanced_filter_count": sum(
            bool(form.cleaned_data[key])
            for key in (
                "category",
                "stage",
                "author",
                "date_from",
                "date_to",
                "only_mine",
            )
        ),
    }


@login_required
@require_POST
@transaction.atomic
def save_preset(request):
    from .views import _refuse_other_workspace, current_membership

    client_id = request.POST.get("workspace", "")
    current = current_membership(request)
    if not current:
        raise Http404
    if str(current.workspace_id) != client_id:
        # Keep the target explicit so a workspace switch in a different tab cannot move the write.
        from apps.members.access import effective_workspace_membership

        try:
            other = effective_workspace_membership(request.user, UUID(client_id))
        except ValueError as exc:
            raise Http404 from exc
        if not other or other.workspace.is_archived:
            raise Http404
        return JsonResponse({"error": _refuse_other_workspace(request, other)}, status=409)
    if current.workspace_role == "viewer":
        return JsonResponse({"error": "You can use saved views on this board."}, status=403)

    action = request.POST.get("action")
    if action not in {"create", "rename", "update", "delete", "default"}:
        return JsonResponse({"error": "Choose a view action."}, status=400)

    # Serialize changes for the workspace across both scopes, including default hand-offs.
    Workspace.objects.select_for_update().get(pk=current.workspace_id)
    if action == "create":
        scope = request.POST.get("scope")
        if scope not in {"personal", "shared"}:
            return JsonResponse({"error": "Choose who can see this view."}, status=400)
        preset = BoardPreset(workspace_id=current.workspace_id, owner=request.user if scope == "personal" else None)
    else:
        preset = preset_for_key(visible_presets(current), request.POST.get("id", ""))

    fields = []
    if action in {"create", "rename"}:
        name = request.POST.get("name", "").strip()
        if not name or len(name) > BoardPreset._meta.get_field("name").max_length:
            return JsonResponse({"error": "Enter a view name of up to 80 characters."}, status=400)
        preset.name = name
        fields.append("name")
    if action in {"create", "update"}:
        form = BoardFilters(request.POST, workspace_id=current.workspace_id)
        if not form.is_valid():
            return JsonResponse(
                {"error": " ".join(message for errors in form.errors.values() for message in errors)}, status=400
            )
        try:
            preset.properties = parse_properties(request.POST["properties"])
        except (KeyError, ValidationError):
            return JsonResponse({"error": "Choose valid card properties."}, status=400)
        preset.filters = form.as_params()
        fields.extend(("properties", "filters"))
    if action == "delete":
        preset.delete()
        return JsonResponse({"url": board_url(current.workspace_id)})
    if action == "default":
        preset.is_default = request.POST.get("enabled") == "1"
        if preset.is_default:
            BoardPreset.objects.filter(
                workspace_id=preset.workspace_id, owner_id=preset.owner_id, is_default=True
            ).exclude(pk=preset.pk).update(is_default=False)
        fields.append("is_default")

    if action == "create":
        preset.save()
    else:
        preset.save(update_fields=fields)
    return JsonResponse({"url": board_url(current.workspace_id, preset.pk)})
