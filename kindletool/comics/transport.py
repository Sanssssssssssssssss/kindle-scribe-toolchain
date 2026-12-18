"""One bounded, thread-safe image connection pool for a download operation."""
import ssl
from time import sleep
from urllib.parse import urlsplit, urljoin
from urllib.request import getproxies, proxy_bypass

MAX_WORKERS = 16


class ImageTransport:
    def __init__(self, backend):
        import urllib3

        self.backend = backend
        self.http = urllib3
        options = dict(num_pools=8, maxsize=MAX_WORKERS, block=True,
                       ssl_context=ssl.create_default_context())
        self.direct = urllib3.PoolManager(**options)
        self.proxies = {k: urllib3.ProxyManager(v, **options)
                        for k, v in getproxies().items()
                        if k in ('https', 'http') and v.startswith(('https://', 'http://'))}

    def request(self, url, timeout):
        for _ in range(4):
            parts = urlsplit(url)
            if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username:
                raise self.backend.ApiRequestError('Invalid page URL')
            pool = self.proxies.get(parts.scheme, self.direct)
            if pool is not self.direct and proxy_bypass(parts.hostname):
                pool = self.direct
            response = pool.request('GET', url, headers=self.backend.IMAGE_HEADERS,
                                    timeout=timeout, redirect=False, retries=False)
            location = response.get_redirect_location()
            if not location:
                return response
            url = urljoin(url, location)
            if parts.scheme == 'https' and urlsplit(url).scheme != 'https':
                raise self.backend.ApiRequestError('Refusing an insecure page redirect')
        raise self.backend.ApiRequestError('Too many page redirects')

    def __call__(self, url, *, timeout, retries, retry_base_sec, retry_jitter_sec):
        for attempt in range(max(0, retries) + 1):
            delay = 0
            try:
                r = self.request(url, timeout)
                if r.status == 200:
                    media = r.headers.get('Content-Type', '').split(';')[0].strip().lower()
                    extension = {'image/webp': 'webp', 'image/jpeg': 'jpg'}.get(media)
                    if extension:
                        return r.data, extension
                    raise self.backend.ApiRequestError('Unsupported page content type')
                reason = f'HTTP {r.status}'
                if r.status not in self.backend.RETRYABLE_HTTP_CODES:
                    break
                try:
                    delay = self.http.util.Retry().get_retry_after(r) or 0
                except self.http.exceptions.InvalidHeader:
                    pass
                if delay > 60:
                    reason += f', resume after {delay}s'
                    break
            except (OSError, self.http.exceptions.HTTPError) as exc:
                reason = type(exc).__name__
            if attempt < retries:
                if delay:
                    sleep(delay)
                else:
                    self.backend.backoff_sleep(retry_base_sec, retry_jitter_sec, attempt)
        # Signed query strings and HTTP response bodies must not reach agent logs.
        raise self.backend.ApiRequestError('Image request failed: ' + reason)
