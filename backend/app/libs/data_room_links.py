"""Check whether a published source link opens without the owner's session."""

from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from time import monotonic

import httpx

_link_cache: dict[str, tuple[float, bool]] = {}


async def link_opens_for_investor(url: str) -> bool:
    host = (urlparse(url).hostname or '').lower()
    if host not in ('drive.google.com', 'docs.google.com', 'onedrive.live.com', '1drv.ms') and not host.endswith('.sharepoint.com'):
        return False
    cached = _link_cache.get(url)
    if cached and cached[0] > monotonic():
        return cached[1]
    is_microsoft = host not in ('drive.google.com', 'docs.google.com')
    check_url = url
    if is_microsoft:
        parsed = urlparse(url)
        query = dict(parse_qsl(parsed.query, keep_blank_values=True))
        query['download'] = '1'
        check_url = urlunparse(parsed._replace(query=urlencode(query)))
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=7) as client:
            async with client.stream('GET', check_url, headers={'User-Agent': 'CitizenBank-InvestorLinkCheck/1.0'}) as response:
                destination = (urlparse(str(response.url)).hostname or '').lower()
                accessible = (response.status_code == 200
                              and destination not in ('login.microsoftonline.com', 'login.live.com', 'accounts.google.com')
                              and not response.headers.get('X-Forms_Based_Auth_Required')
                              and (not is_microsoft or response.headers.get('content-type', '').lower().startswith('application/')))
    except httpx.HTTPError:
        accessible = False
    _link_cache[url] = (monotonic() + 300, accessible)
    return accessible
