"""Where Home Assistant's own sign-in returns to, so that the iOS app needs no web server.

The app opens Home Assistant's sign-in page with this address as the redirect. This page hands
the code to the app through the app's address scheme. The app exchanges the code itself, with
the verifier only it knows, so nothing here is secret for long, and no token is ever seen here.
"""
from __future__ import annotations

from urllib.parse import urlencode

from aiohttp import web

from homeassistant.helpers.http import HomeAssistantView

from .const import CONTRACT_OLDEST, CONTRACT_VERSION, DOMAIN

APP_ADDRESS = "secure-alarm-companion://sign-in"  # a constant, so it cannot redirect elsewhere
PASSED_ON = ("code", "state", "error")
MAX_VALUE = 2048
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class SignInView(HomeAssistantView):
    url = f"/api/{DOMAIN}/sign_in"
    name = f"api:{DOMAIN}:sign_in"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        values = {key: request.query[key][:MAX_VALUE] for key in PASSED_ON if key in request.query}
        if "code" in values or "error" in values:
            return web.Response(status=302, headers={
                **HEADERS, "Location": f"{APP_ADDRESS}?{urlencode(values)}"})
        # The app asks for this before it opens the sign-in page.
        return self.json({"contract": {"version": CONTRACT_VERSION, "oldest": CONTRACT_OLDEST}},
                         headers=HEADERS)
