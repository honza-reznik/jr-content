from collections import Counter
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from django.urls import Resolver404, get_script_prefix, resolve
from django.utils.http import url_has_allowed_host_and_scheme

from apps.composer.models import PlatformPost

OUTPUT_TABS = ("content", "caption", "publish", "thumbnails", "approval")
RETURN_VIEWS = {
    "calendar:calendar",
    "calendar:queue_detail",
    "composer:drafts_list",
    "jrc_production:board",
    "jrc_production:content_detail",
    "jrc_production:overview_board",
    "jrc_production:overview_content",
    "jrc_production:trash",
    "notifications:list",
    "organizations:cross_workspace_calendar",
}


def detail_return_to(request, detail_path=None):
    """Carry the same-site source through tab changes and form redirects."""
    detail_path = detail_path or request.path
    try:
        source = urlsplit(request.META.get("HTTP_REFERER", ""))
        origin = urlsplit(request.build_absolute_uri("/"))
        if (source.scheme, source.netloc) != (origin.scheme, origin.netloc):
            source = urlsplit("")
    except ValueError:
        source = urlsplit("")

    if "return" in request.GET:
        target = request.GET["return"]
    elif source.path == detail_path:
        target = parse_qs(source.query).get("return", [""])[0]
    else:
        target = source.path + (f"?{source.query}" if source.query else "")

    if not target or len(target) > 2048 or not url_has_allowed_host_and_scheme(target, allowed_hosts=set()):
        return ""
    path = unquote(urlsplit(target).path)
    prefix = get_script_prefix()
    if (
        not target.startswith("/")
        or not path.startswith(prefix)
        or path.startswith("//")
        or path == detail_path
        or "\\" in path
        or any(ord(char) < 32 for char in path)
        or any(segment in {".", ".."} for segment in path.split("/"))
    ):
        return ""
    try:
        match = resolve(path[len(prefix) - 1 :], urlconf=getattr(request, "urlconf", None))
    except Resolver404:
        return ""
    if match.view_name not in RETURN_VIEWS:
        return ""
    return target


def tab_query(tab, *, output=None, return_to="", output_format="", item=None, version=None):
    params = {"tab": tab}
    if output:
        params["output"] = output
    if output_format:
        params["format"] = output_format
    if item:
        params["item"] = item
    if version:
        params["version"] = version
    if return_to:
        params["return"] = return_to
    return "?" + urlencode(params)


def channel_enabled(account, *, require_profile=False):
    return getattr(getattr(account, "jrc_channel", None), "is_enabled", not require_profile)


def ordered_outputs(post, *, include_trashed=False):
    outputs = PlatformPost.all_objects if include_trashed else PlatformPost.objects
    variants = outputs.filter(post=post, social_account__workspace_id=post.workspace_id).select_related(
        "social_account__jrc_channel"
    )
    return sorted(variants, key=lambda variant: variant.output_sort_key)


def enabled_outputs(post):
    return [variant for variant in ordered_outputs(post) if channel_enabled(variant.social_account)]


def selected_output(outputs, key):
    return next((output for output in outputs if str(output.pk) == key), outputs[0] if outputs else None)


def output_tabs(outputs, selected, tab, return_to, marks=None):
    """Build navigation for a tab that shows one output at a time.

    ``marks``: an optional short state per output id shown in its tab (Approval, P2-B49).
    """
    accounts = {}
    groups = Counter()
    names = Counter()
    handles = Counter()
    for output in outputs:
        account = output.social_account
        platform = "instagram" if account.platform == "instagram_login" else account.platform
        group = (platform, output.display_name)
        name = account.jrc_channel_name or account.jrc_platform_name
        accounts[output.pk] = (group, name)
        groups[group] += 1
        names[group, name.casefold()] += 1
        handles[group, account.account_handle.casefold()] += 1
    items = []
    for output in outputs:
        group, name = accounts[output.pk]
        account = output.social_account
        qualifier = ""
        if groups[group] > 1:
            qualifier = name
            if names[group, name.casefold()] > 1:
                handle = account.account_handle
                qualifier = handle if handle and handles[group, handle.casefold()] == 1 else str(account.pk)[:8]
        items.append(
            {
                "id": output.pk,
                "account": account,
                "format": output.display_name,
                "qualifier": qualifier,
                "title": output.output_title,
                "selected": output == selected,
                "mark": (marks or {}).get(output.pk, ""),
                "url": tab_query(tab, output=output.pk, return_to=return_to),
            }
        )
    return items
