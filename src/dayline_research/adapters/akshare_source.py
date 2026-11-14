"""Optional, bounded AKShare collection, run in a separate research process."""
from datetime import datetime, timezone
import time
from urllib.parse import urlsplit


class SourceAccessRejected(RuntimeError):
    pass


def collect(function, parameters, request_budget=8):
    import akshare as ak
    from akshare.utils import http
    import requests

    ak.set_timeout((5, 10))
    original_send = requests.Session.send
    original_curl = http.curl_request
    requests_seen = []

    def observed(url, call):
        if len(requests_seen) >= request_budget:
            raise RuntimeError('本次接口请求额度已用完')
        if requests_seen:
            time.sleep(1)
        url = urlsplit(url)
        entry = {'host': url.hostname, 'path': url.path}
        requests_seen.append(entry)
        try:
            response = call()
            entry['status'] = response.status_code
            location = response.headers.get('Location', '')
            if (response.status_code in (401, 403, 412, 429) or
                    '/account/login' in location or '/account/login' in url.path):
                raise SourceAccessRejected(f'HTTP {response.status_code} 或要求登录')
            return response
        except Exception as exc:
            entry['error'] = type(exc).__name__
            raise

    def send(session, request, **kwargs):
        return observed(request.url, lambda: original_send(session, request, **kwargs))

    def curl_request(method, url, **kwargs):
        return observed(url, lambda: original_curl(method, url, **kwargs))

    start = time.monotonic()
    requests.Session.send = send
    http.curl_request = curl_request
    result = {'function': function, 'parameters': parameters, 'version': ak.__version__,
              'requests': requests_seen}
    try:
        frame = getattr(ak, function)(**parameters)
        result.update(status='ok' if len(frame) else 'empty', rows=len(frame),
                      data=frame.to_json(orient='split', date_format='iso', force_ascii=False))
    except Exception as exc:
        result.update(status='failed', error_type=type(exc).__name__, error=str(exc)[:400],
                      stop_source=isinstance(exc, SourceAccessRejected) or
                      type(exc).__name__ == 'Push2RateLimitError')
    finally:
        requests.Session.send = original_send
        http.curl_request = original_curl
    result.update(retrieved_at=datetime.now(timezone.utc).isoformat(),
                  seconds=round(time.monotonic() - start, 3))
    return result
