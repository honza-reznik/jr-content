from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from apps.members.access import effective_workspace_membership
from apps.social_accounts.models import SocialAccount
from apps.workspaces.colors import PALETTE

from .forms import AddChannelForm, ChannelColorForm, ChannelDetailsForm, WorkspaceColorForm
from .icons import validated_icon
from .models import ChannelProfile
from .services import (
    FormatChangeConfirmationError,
    FormatConflictError,
    change_channel_format,
    create_manual_channel,
    formats_revision,
    set_channel_enabled,
)
from .tasks import schedule_website_icon


def _membership(request, workspace_id, *, editing=False, permission=None):
    membership = effective_workspace_membership(request.user, workspace_id)
    if membership is None or membership.workspace.is_archived:
        raise Http404
    grants = membership.effective_permissions
    if membership.workspace_role not in {"owner", "manager"} and not any(
        grants.get(key) for key in ("manage_workspace_settings", "manage_social_accounts", "manage_formats")
    ):
        raise PermissionDenied("You do not have permission to manage workspace settings.")
    if editing:
        permission = "manage_social_accounts"
    if permission and not grants.get(permission):
        raise PermissionDenied("You do not have permission to change this setting.")
    return membership


def _account(workspace_id, account_id):
    return get_object_or_404(
        SocialAccount.objects.select_related("jrc_channel"),
        pk=account_id,
        workspace_id=workspace_id,
        jrc_channel__isnull=False,
    )


def _format_fields(account):
    from apps.composer.models import PlatformPost
    from apps.composer.output_formats import channel_settings, formats_for

    names = formats_for(account.platform)
    settings = channel_settings(account)
    enabled = {row["format"] for row in settings}
    used = dict(
        PlatformPost.all_objects.filter(social_account=account)
        .values("output_format")
        .annotate(n=Count("pk"))
        .values_list("output_format", "n")
    )
    return {
        "revision": formats_revision(account.jrc_channel),
        "formats": [
            {
                **row,
                "custom": "name" in row,
                "name": row.get("name") or names[row["format"]],
                "used": used.get(row["format"], 0),
            }
            for row in settings
        ],
        "available_formats": [
            {"format": value, "name": name, "used": used.get(value, 0)}
            for value, name in names.items()
            if value not in enabled
        ],
    }


def _profile(
    request,
    membership,
    *,
    add_form=None,
    color_form=None,
):
    accounts = list(
        SocialAccount.objects.filter(workspace=membership.workspace, jrc_channel__isnull=False)
        .select_related("jrc_channel")
        .order_by("created_at", "id")
    )
    channels = [{"account": account, "profile": account.jrc_channel} for account in accounts]
    return render(
        request,
        "jrc_channels/profile.html",
        {
            "workspace": membership.workspace,
            "can_change_color": membership.effective_permissions.get("manage_workspace_settings", False),
            "color_palette": PALETTE,
            "color_form": color_form
            if color_form is not None
            else WorkspaceColorForm(initial={"color": membership.workspace.accent_color}),
            "settings_active": "profile",
            "can_manage_channels": membership.effective_permissions.get("manage_social_accounts", False),
            "can_manage_formats": membership.effective_permissions.get("manage_formats", False),
            "channels": channels,
            "enabled_count": sum(a.jrc_channel.is_enabled for a in accounts),
            "add_form": add_form if add_form is not None else AddChannelForm(auto_id="add-%s"),
        },
    )


def _channel_settings_context(request, membership, account, tab, *, edit_form=None, channel_color_form=None):
    can_manage_channels = membership.effective_permissions.get("manage_social_accounts", False)
    can_manage_formats = membership.effective_permissions.get("manage_formats", False)
    can_manage_colors = membership.effective_permissions.get("manage_social_accounts", False)
    channel = {
        "account": account,
        "profile": account.jrc_channel,
        "form": edit_form
        if edit_form is not None
        else ChannelDetailsForm(
            initial={
                "name": account.jrc_channel.display_name or account.account_name,
                "profile_url": account.jrc_channel.profile_url,
            },
            auto_id=f"channel-{account.pk}-%s",
        ),
        "color_form": channel_color_form
        if channel_color_form is not None
        else ChannelColorForm(initial={"color": account.jrc_accent_color}, auto_id=f"colour-{account.pk}-%s"),
    }
    if can_manage_formats:
        channel.update(_format_fields(account))
    return {
        "workspace": membership.workspace,
        "settings_active": "profile",
        "can_manage_channels": can_manage_channels,
        "can_manage_formats": can_manage_formats,
        "can_manage_colors": can_manage_colors,
        "color_palette": PALETTE,
        "channel": channel,
        "tab": tab,
    }


@login_required
def channel_settings_default(request, workspace_id, account_id):
    return redirect("jrc_channels:channel_settings", workspace_id=workspace_id, account_id=account_id, tab="general")


@login_required
def channel_settings(request, workspace_id, account_id, tab):
    if tab not in {"general", "formats", "colours"}:
        raise Http404
    membership = _membership(request, workspace_id)
    account = _account(workspace_id, account_id)
    return render(
        request,
        "jrc_channels/channel_settings.html",
        _channel_settings_context(request, membership, account, tab),
    )


@login_required
@require_POST
def channel_formats(request, workspace_id, account_id):
    from apps.composer.output_formats import channel_format_name, is_custom_format

    membership = _membership(request, workspace_id, permission="manage_formats")
    account = _account(workspace_id, account_id)
    action = request.POST.get("action")
    output_format = request.POST.get("format")
    revision = request.POST.get("revision", "")
    ajax = request.headers.get("Accept") == "application/json"
    formats_location = reverse(
        "jrc_channels:channel_settings",
        kwargs={"workspace_id": workspace_id, "account_id": account.pk, "tab": "formats"},
    )
    try:
        profile = change_channel_format(
            account,
            action,
            output_format,
            allows_images=request.POST.get("allows_images") == "1" if "allows_images" in request.POST else None,
            confirmed_outputs=request.POST.get("confirmed_outputs"),
            name=request.POST.get("name", ""),
            expected_revision=revision,
        )
    except FormatChangeConfirmationError as exc:
        format_name = channel_format_name(account, output_format)
        count = exc.output_count
        outputs = "1 saved output" if count == 1 else f"{count} saved outputs"
        message = (
            f"{outputs} will keep this format."
            if action == "remove" and is_custom_format(output_format)
            else f"{outputs} {'has' if count == 1 else 'have'} images. Existing images will stay. "
            "You will no longer be able to add images to these outputs."
        )
        title = f"Remove {format_name}?" if action == "remove" else f"Turn off images for {format_name}?"
        confirmation = {"title": title, "message": message, "count": count}
        if ajax:
            return JsonResponse({"confirmation": confirmation}, status=409)
        return render(
            request,
            "jrc_channels/confirm_format_change.html",
            {
                "workspace": membership.workspace,
                "settings_active": "profile",
                "account": account,
                "action": action,
                "output_format": output_format,
                "confirmation": confirmation,
                "formats_location": formats_location,
                "revision": revision,
            },
        )
    except FormatConflictError as exc:
        if ajax:
            return JsonResponse({"error": str(exc), "reload": True}, status=409)
        messages.error(request, str(exc))
    except ValidationError as exc:
        error = " ".join(exc.messages)
        if ajax:
            return JsonResponse({"error": error}, status=400)
        messages.error(request, error)
    else:
        if ajax:
            account.jrc_channel = profile
            channel = {"account": account, **_format_fields(account)}
            html = render_to_string(
                "jrc_channels/format_fields.html", {"channel": channel, "workspace": membership.workspace}, request
            )
            return JsonResponse({"html": html})
        messages.success(request, "Channel formats saved.")
    return redirect(formats_location)


@login_required
@require_http_methods(["GET", "POST"])
def client_profile(request, workspace_id):
    membership = _membership(request, workspace_id, editing=request.method == "POST")
    if request.method == "POST":
        form = AddChannelForm(request.POST, auto_id="add-%s")
        if form.is_valid():
            values = form.cleaned_data
            account = create_manual_channel(
                membership.workspace,
                values["platform"],
                values["name"],
                display_name=values["name"],
                profile_url=values["profile_url"],
            )
            schedule_website_icon(account)
            messages.success(request, f"{values['name']} added.")
            return redirect("jrc_channels:profile", workspace_id=workspace_id)
        return _profile(request, membership, add_form=form)
    return _profile(request, membership)


@login_required
@require_POST
def channel_edit(request, workspace_id, account_id):
    membership = _membership(request, workspace_id, editing=True)
    account = _account(workspace_id, account_id)
    form = ChannelDetailsForm(request.POST, auto_id=f"channel-{account.pk}-%s")
    if not form.is_valid():
        return render(
            request,
            "jrc_channels/channel_settings.html",
            _channel_settings_context(request, membership, account, "general", edit_form=form),
        )
    with transaction.atomic():
        # Use the same lock order as set_channel_enabled to keep edits and toggles safe.
        account = SocialAccount.objects.select_for_update().get(pk=account.pk)
        profile = ChannelProfile.objects.select_for_update().get(social_account=account)
        account.jrc_channel = profile
        # Freeze the existing default before a rename or a different website can
        # change how a custom channel (e.g. Forendors) is recognised.
        if not profile.color:
            profile.color = account.jrc_accent_color
        account.account_name = form.cleaned_data["name"]
        account.save(update_fields=["account_name", "updated_at"])
        link_changed = profile.profile_url != form.cleaned_data["profile_url"]
        profile.display_name = form.cleaned_data["name"]
        profile.profile_url = form.cleaned_data["profile_url"]
        old_favicon = profile.favicon.name if link_changed else ""
        if link_changed:
            profile.favicon = ""
        profile.save(update_fields=["display_name", "profile_url", "favicon", "color", "updated_at"])
        if old_favicon:
            transaction.on_commit(lambda: profile.favicon.storage.delete(old_favicon))
        if link_changed:
            # Pass the locked, current profile to the scheduling helper.
            account.jrc_channel = profile
            schedule_website_icon(account)
    messages.success(request, "Channel details saved.")
    return redirect("jrc_channels:channel_settings", workspace_id=workspace_id, account_id=account.pk, tab="general")


@login_required
@require_POST
def channel_toggle(request, workspace_id, account_id):
    _membership(request, workspace_id, editing=True)
    account = _account(workspace_id, account_id)
    value = request.POST.get("enabled")
    if value not in {"true", "false"}:
        messages.error(request, "Choose whether to turn this channel on or off.")
    else:
        set_channel_enabled(account, enabled=value == "true")
        messages.success(
            request, "Channel turned on." if value == "true" else "Channel turned off. Your posts are kept."
        )
    return redirect("jrc_channels:profile", workspace_id=workspace_id)


@login_required
@require_POST
def workspace_color(request, workspace_id):
    membership = _membership(request, workspace_id, permission="manage_workspace_settings")
    form = WorkspaceColorForm(request.POST)
    if not form.is_valid():
        return _profile(request, membership, color_form=form)
    workspace = membership.workspace
    workspace.primary_color = form.cleaned_data["color"]
    workspace.save(update_fields=["primary_color", "updated_at"])
    messages.success(request, "Workspace colour saved.")
    return redirect("jrc_channels:profile", workspace_id=workspace_id)


@login_required
@require_POST
def channel_icon(request, workspace_id, account_id):
    _membership(request, workspace_id, editing=True)
    account = _account(workspace_id, account_id)
    if account.platform != "custom":
        raise PermissionDenied("Known platforms use their built-in icon.")
    remove = request.POST.get("remove_icon") == "1"
    try:
        image = None if remove else validated_icon(request.FILES.get("icon"))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(
            "jrc_channels:channel_settings", workspace_id=workspace_id, account_id=account.pk, tab="general"
        )
    with transaction.atomic():
        profile = ChannelProfile.objects.select_for_update().get(social_account=account)
        old_name = profile.icon.name
        storage = profile.icon.storage
        profile.icon = image or ""
        profile.save(update_fields=["icon", "updated_at"])
        if old_name:
            transaction.on_commit(lambda: storage.delete(old_name))
    restored = "Website icon restored." if profile.favicon else "Default channel icon restored."
    messages.success(request, "Channel icon saved." if image else restored)
    return redirect("jrc_channels:channel_settings", workspace_id=workspace_id, account_id=account.pk, tab="general")


@login_required
@require_POST
def channel_color(request, workspace_id, account_id):
    membership = _membership(request, workspace_id, editing=True)
    account = _account(workspace_id, account_id)
    form = ChannelColorForm(request.POST, auto_id=f"colour-{account.pk}-%s")
    if not form.is_valid():
        return render(
            request,
            "jrc_channels/channel_settings.html",
            _channel_settings_context(request, membership, account, "colours", channel_color_form=form),
        )
    profile = account.jrc_channel
    profile.color = form.cleaned_data["color"]
    profile.save(update_fields=["color", "updated_at"])
    messages.success(request, "Channel colour saved.")
    return redirect("jrc_channels:channel_settings", workspace_id=workspace_id, account_id=account.pk, tab="colours")


@login_required
@require_POST
def channel_favicon(request, workspace_id, account_id):
    from .favicons import refresh_favicon

    _membership(request, workspace_id, editing=True)
    account = _account(workspace_id, account_id)
    if account.platform != "custom":
        raise PermissionDenied("Known platforms use their built-in icon.")
    source_url = account.jrc_channel.profile_url
    try:
        changed = refresh_favicon(account.pk, source_url)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(
            "jrc_channels:channel_settings", workspace_id=workspace_id, account_id=account.pk, tab="general"
        )
    if changed:
        messages.success(request, "Website icon refreshed. An uploaded icon takes priority.")
    else:
        messages.error(request, "The profile link changed. Refresh the website icon again.")
    return redirect("jrc_channels:channel_settings", workspace_id=workspace_id, account_id=account.pk, tab="general")
