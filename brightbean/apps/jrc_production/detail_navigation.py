from collections import Counter
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from django.urls import get_script_prefix
from django.utils.http import url_has_allowed_host_and_scheme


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
    if (
        not target.startswith("/")
        or not path.startswith(get_script_prefix())
        or path.startswith("//")
        or path == detail_path
        or "\\" in path
        or any(ord(char) < 32 for char in path)
        or any(segment in {".", ".."} for segment in path.split("/"))
    ):
        return ""
    return target


def tab_query(tab, *, output=None, return_to=""):
    params = {"tab": tab}
    if output:
        params["output"] = output
    if return_to:
        params["return"] = return_to
    return "?" + urlencode(params)


def selected_output(outputs, key):
    return next((output for output in outputs if str(output.pk) == key), outputs[0] if outputs else None)


def output_tabs(outputs, selected, tab, return_to):
    """Build navigation for a tab that shows one enabled output at a time."""
    accounts = {}
    groups = Counter()
    names = Counter()
    handles = Counter()
    for output in outputs:
        account = output.social_account
        platform = "instagram" if account.platform == "instagram_login" else account.platform
        group = (platform, output.format_name)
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
                "format": output.format_name,
                "qualifier": qualifier,
                "title": output.output_title,
                "selected": output == selected,
                "url": tab_query(tab, output=output.pk, return_to=return_to),
            }
        )
    return items
