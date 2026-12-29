"""Thin wrapper over Jackett's REST API for listing and configuring indexers."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import requests
import xml.etree.ElementTree as ET

# Setting an indexer up makes Jackett log in to the tracker, through the VPN
# and sometimes FlareSolverr.
TRACKER_TIMEOUT = 100
# The fields Jackett reads back. It only shows the others (displayinfo, displayimage).
INPUT_TYPES = ("inputstring", "password", "inputbool", "inputcheckbox",
               "inputselect", "inputtags", "hiddendata")


class JackettError(Exception):
    """Jackett can't be reached or said no. The text is for the page: it never
    has the request's address in it, because that holds the API key."""


class JackettClient:
    """Jackett API client scoped to one host+key.

    The relevant endpoints:
      GET  /api/v2.0/indexers/all/results/torznab/api?t=indexers&configured=false
      GET  /api/v2.0/indexers/all/results/torznab/api?t=indexers&configured=true
      POST /api/v2.0/indexers/<id>/config
      GET  /api/v2.0/indexers/<id>/config
      DELETE /api/v2.0/indexers/<id>

    The API key opens only the first two. The others are for Jackett's own
    pages and want the cookies its dashboard hands out, so _sign_in() goes there
    first.
    """

    def __init__(self, base_url: str, api_key: str, timeout: int = 10):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.session = requests.Session()
        self.signed_in = False

    def _call(self, method: str, path: str, **options: Any) -> requests.Response:
        options.setdefault("timeout", self.timeout)
        try:
            return self.session.request(method, self.base_url + path, **options)
        except requests.Timeout:
            raise JackettError("Jackett didn't answer in time. The tracker may be slow "
                               "or blocked; try again.") from None
        except requests.RequestException:
            raise JackettError("Jackett isn't reachable.") from None

    def _sign_in(self) -> None:
        if self.signed_in:
            return
        page = self._call("GET", "/UI/Dashboard")
        if urlsplit(page.url).path.lower().endswith("/ui/login"):
            raise JackettError("Jackett has an admin password, so the editor can't change its "
                               "indexers. Use Jackett's own page instead.")
        self.signed_in = True

    def _indexer(self, method: str, indexer_id: str, tail: str = "", **options: Any) -> requests.Response:
        self._sign_in()
        reply = self._call(method, f"/api/v2.0/indexers/{indexer_id}{tail}",
                           timeout=TRACKER_TIMEOUT, **options)
        if reply.status_code >= 400:
            raise JackettError(_reason(reply))
        return reply

    def ping(self) -> bool:
        try:
            return self._call("GET", "/UI/Dashboard").status_code < 500
        except JackettError:
            return False

    def list_indexers(self, configured: bool | None = None) -> list[dict[str, Any]]:
        """Return a list of {id, name, type, description, configured}.

        Jackett returns Torznab XML here; parse to a flat list.
        """
        params = {"t": "indexers", "apikey": self.api_key}
        if configured is True:
            params["configured"] = "true"
        elif configured is False:
            params["configured"] = "false"
        reply = self._call("GET", "/api/v2.0/indexers/all/results/torznab/api", params=params)
        if reply.status_code >= 400:
            raise JackettError(_reason(reply))
        return _parse_indexer_xml(reply.text)

    def get_config_schema(self, indexer_id: str) -> list[dict[str, Any]]:
        """Return the per-field schema Jackett wants for a given indexer.

        Each item: {id, type, name, value}; the types are INPUT_TYPES,
        'displayinfo' and 'displayimage' (a captcha). Asking for it makes Jackett
        fetch a new captcha, so don't between showing one and saving its answer.
        """
        try:
            schema = self._indexer("GET", indexer_id, "/config").json()
        except ValueError:
            schema = None
        if not isinstance(schema, list):
            raise JackettError("Jackett sent something other than this indexer's settings.")
        return schema

    def configure(self, indexer_id: str, config: list[dict[str, Any]]) -> None:
        self._indexer("POST", indexer_id, "/config", json=config)

    def delete(self, indexer_id: str) -> None:
        self._indexer("DELETE", indexer_id)


def _reason(reply: requests.Response) -> str:
    """What Jackett says went wrong: JSON with an "error", or a line of text."""
    try:
        said = reply.json()
        said = said.get("error") if isinstance(said, dict) else None
    except ValueError:
        said = reply.text if "html" not in reply.headers.get("Content-Type", "") else None
    return f"Jackett said: {str(said).strip()[:500]}" if said else f"Jackett answered with error {reply.status_code}."


def _parse_indexer_xml(xml_text: str) -> list[dict[str, Any]]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[dict[str, Any]] = []
    for ind in root.findall(".//indexer"):
        out.append({
            "id": ind.attrib.get("id", ""),
            "name": (ind.findtext("title") or "").strip(),
            "description": (ind.findtext("description") or "").strip(),
            "type": (ind.findtext("type") or "").strip(),
            "language": (ind.findtext("language") or "").strip(),
            "configured": (ind.findtext("configured") or "").strip().lower() == "true",
        })
    return out
