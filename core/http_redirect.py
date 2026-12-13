from urllib.request import HTTPRedirectHandler


class StopRedirect(HTTPRedirectHandler):
    """Expose the first redirect without sending a request to its destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None
