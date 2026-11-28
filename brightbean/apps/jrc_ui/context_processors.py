# JR Content: přidáno 2026-10-23 (blok F2-B10), AGPL-3.0.
import os

from .features import MVP_FEATURES, enabled


def ui_context(request):
    return {
        "jrc_features": {feature: enabled(feature) for feature in MVP_FEATURES},
        "jrc_app_name": "JR Content",
        "jrc_logo": "img/jrc-logo.svg",
        "jrc_source_version": os.environ.get("JRC_SOURCE_VERSION", "unknown"),
    }


def sidebar_context(request):
    from apps.common.context_processors import sidebar_context as upstream_sidebar

    context = upstream_sidebar(request)
    for channel in context.get("sidebar_channels", []):
        channel.jrc_sidebar_name = channel.jrc_channel_name or channel.account_handle or channel.jrc_platform_name
    if not enabled("connections"):
        context["sidebar_connectable_platforms"] = []
    if not enabled("reviews"):
        context["show_review_banner"] = False
    return context


def onboarding_checklist(request):
    if not enabled("onboarding"):
        return {}
    from apps.onboarding.context_processors import onboarding_checklist as upstream_checklist

    return upstream_checklist(request)
