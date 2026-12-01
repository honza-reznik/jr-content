"""Saved filters and card properties for the Content board."""

from urllib.parse import urlencode
from uuid import UUID

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.composer.models import ContentCategory, Post
from apps.members.permissions import review_available
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

from .models import BoardPreset, BoardPropertyPreference, PipelineStage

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
BOARD_QUERY_KEY = "jrc_board_query"


def board_stage_choices(workspace):
    if workspace is None or review_available(workspace):
        return PipelineStage.choices
    return [
        (value, label)
        for value, label in PipelineStage.choices
        if value not in {PipelineStage.REVIEW, PipelineStage.APPROVED}
    ]


class BoardFilters(forms.Form):
    channel = forms.ChoiceField(required=False, error_messages={"invalid_choice": "Choose a channel of this client."})
    category = forms.ChoiceField(required=False, label="Category")
    stage = forms.ChoiceField(required=False, label="Stage")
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

    def __init__(self, data, *, workspace_id, stage_choices, stored=None):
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
                *((str(c.pk), c.jrc_channel_title) for c in channels),
            ],
            "category": [("", "All categories"), *((str(pk), name) for pk, name in categories)],
            "author": [("", "All authors"), *((str(u.pk), u.display_name) for u in authors.order_by("name", "pk"))],
            "stage": [("", "All stages"), *stage_choices],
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
            self.add_error("date_to", "The end date must be on or after the start date.")
        return data

    def as_params(self):
        values = self.cleaned_data.copy()
        for key in ("date_from", "date_to"):
            if values.get(key):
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


def board_preferences(request, membership, stage_choices):
    data = request.GET
    workspace_id = membership.workspace_id if membership else None
    presets = list(visible_presets(membership)) if membership else []
    shared_default = next((p for p in presets if p.is_default and p.owner_id is None), None)
    personal_default = next((p for p in presets if p.is_default and p.owner_id is not None), None)
    default = personal_default or shared_default
    presets = [p for p in presets if not p.is_builtin]
    key = data.get("view", "")
    active = next((p for p in presets if str(p.pk) == key), None)
    unavailable = bool(key and key != BUILTIN_VIEW and active is None)
    if unavailable:
        data = QueryDict()
        key = ""
    if not key and default and not default.is_builtin:
        active = default

    client = str(workspace_id) if workspace_id else ""
    fields = {"workspace_id": workspace_id, "stage_choices": stage_choices}
    replace_filters = data.get("filters") == "1"
    stored = active.filters if active and not replace_filters else None
    form = BoardFilters(data, **fields, stored=stored)
    params = {"client": client}
    if key:
        params["view"] = key
    if replace_filters:
        params["filters"] = "1"
    if not form.is_valid():
        last = QueryDict(request.session.get(BOARD_QUERY_KEY, ""))
        from_session = last.get("client") == client and all(
            key in last and last[key] == data.get(key) for key in form.errors
        )
        if not (replace_filters or data.get("resume") == "1" or from_session):
            raise ValidationError([message for errors in form.errors.values() for message in errors])
        # Freeze the remaining filters so a discarded override cannot reappear from the preset.
        normalized = form.as_params()
        params.update(filters="1", **normalized)
        form = BoardFilters(normalized, **fields)
        form.is_valid()
    else:
        normalized = form.as_params()
        params.update({key: normalized.get(key, "") for key in form.fields if key in data})

    properties = active.properties if active else DEFAULT_PROPERTIES
    if "properties" in data:
        properties = parse_properties(data["properties"])
        params["properties"] = ",".join(properties)
    elif membership and (active is None or active.owner_id is None):
        personal = BoardPropertyPreference.objects.filter(
            workspace_id=workspace_id, owner=request.user, preset=active
        ).first()
        if personal is not None:
            properties = personal.properties

    return {
        "board_filter_form": form,
        "board_properties": [(key, label, key in properties) for key, label in PROPERTIES.items()],
        "visible_properties": " ".join(properties),
        "board_presets": presets,
        "active_preset": active,
        "default_preset": default,
        "board_view_key": str(active.pk) if active else BUILTIN_VIEW,
        "board_view_unavailable": unavailable,
        "board_query_params": params,
        "can_share_board_view": bool(membership and membership.effective_permissions.get("share_board_views")),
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


def remember_properties(request, workspace_id):
    try:
        properties = parse_properties(request.POST["properties"])
    except (KeyError, ValidationError):
        return JsonResponse({"error": "Choose valid card properties."}, status=400)
    last = QueryDict(request.session.get(BOARD_QUERY_KEY, ""), mutable=True)
    last_properties = last.pop("properties", None)
    if last.get("client") == str(workspace_id) and last == QueryDict(request.POST.get("source", "")):
        value = ",".join(properties)
        if last_properties != [value]:
            last["properties"] = value
            request.session[BOARD_QUERY_KEY] = last.urlencode()
    return HttpResponse(status=204)


def save_personal_properties(request, membership, preset_id):
    try:
        properties = parse_properties(request.POST["properties"])
    except (KeyError, ValidationError):
        return JsonResponse({"error": "Choose valid card properties."}, status=400)

    preset = None
    if preset_id != BUILTIN_VIEW:
        preset = preset_for_key(visible_presets(membership).filter(is_builtin=False), preset_id)

    if preset and preset.owner_id:
        preset.properties = properties
        preset.save(update_fields=["properties"])
    else:
        BoardPropertyPreference.objects.update_or_create(
            workspace_id=membership.workspace_id,
            owner=request.user,
            preset=preset,
            defaults={"properties": properties},
        )
    return JsonResponse({"saved": True})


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
    action = request.POST.get("action")
    if action == "remember_properties":
        return remember_properties(request, current.workspace_id)
    if action not in {"create", "rename", "update", "delete", "default", "save_personal_properties"}:
        return JsonResponse({"error": "Choose a view action."}, status=400)

    # Serialize changes for the workspace across both scopes, including default hand-offs.
    Workspace.objects.select_for_update().get(pk=current.workspace_id)
    preset_id = request.POST.get("id", "")
    if action == "save_personal_properties":
        return save_personal_properties(request, current, preset_id)
    enabled = request.POST.get("enabled") == "1"
    personal_defaults = BoardPreset.objects.filter(
        workspace_id=current.workspace_id, owner=request.user, is_default=True
    )
    if action == "default" and preset_id == BUILTIN_VIEW:
        if enabled:
            personal_defaults.filter(is_builtin=False).update(is_default=False)
            BoardPreset.objects.get_or_create(
                workspace_id=current.workspace_id,
                owner=request.user,
                is_default=True,
                is_builtin=True,
                defaults={"name": "Board"},
            )
        else:
            personal_defaults.filter(is_builtin=True).delete()
        return JsonResponse({"url": board_url(current.workspace_id, BUILTIN_VIEW)})

    if action == "create":
        scope = request.POST.get("scope")
        if scope not in {"personal", "shared"}:
            return JsonResponse({"error": "Choose who can see this view."}, status=400)
        preset = BoardPreset(workspace_id=current.workspace_id, owner=request.user if scope == "personal" else None)
    else:
        preset = preset_for_key(visible_presets(current).filter(is_builtin=False), preset_id)
    if preset.owner_id is None and not current.effective_permissions.get("share_board_views"):
        return JsonResponse({"error": "You can only change your personal views."}, status=403)

    fields = []
    if action in {"create", "rename"}:
        name = request.POST.get("name", "").strip()
        if not name or len(name) > BoardPreset._meta.get_field("name").max_length:
            return JsonResponse({"error": "Enter a view name of up to 80 characters."}, status=400)
        preset.name = name
        fields.append("name")
    if action in {"create", "update"}:
        form = BoardFilters(
            request.POST, workspace_id=current.workspace_id, stage_choices=board_stage_choices(current.workspace)
        )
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
        preset.is_default = enabled
        if preset.is_default:
            if preset.owner_id is not None:
                personal_defaults.filter(is_builtin=True).delete()
            BoardPreset.objects.filter(
                workspace_id=preset.workspace_id, owner_id=preset.owner_id, is_default=True
            ).exclude(pk=preset.pk).update(is_default=False)
        fields.append("is_default")

    if action == "create":
        preset.save()
    else:
        preset.save(update_fields=fields)
    if action == "update" and preset.owner_id is None:
        BoardPropertyPreference.objects.filter(
            workspace_id=preset.workspace_id, owner=request.user, preset=preset
        ).delete()
    return JsonResponse({"url": board_url(current.workspace_id, preset.pk)})
