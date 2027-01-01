"""How many indexers Jackett has, for the launchpad."""
from __future__ import annotations

import xml.etree.ElementTree as ET

import requests


class JackettError(Exception):
    """Jackett can't be reached or said no. The text never has the request's
    address in it, because that holds the API key."""


class JackettClient:
    def __init__(self, base_url: str, api_key: str, timeout: int = 10):
        self.base_url, self.api_key, self.timeout = base_url.rstrip("/"), api_key, timeout

    def count_indexers(self) -> int:
        """The indexers that are set up. The API key is enough for this one;
        anything that changes them wants a login to Jackett's own page."""
        try:
            with requests.Session() as session:
                session.trust_env = False       # Jackett is on this machine, not behind http_proxy
                reply = session.get(
                    f"{self.base_url}/api/v2.0/indexers/all/results/torznab/api", timeout=self.timeout,
                    params={"t": "indexers", "configured": "true", "apikey": self.api_key})
        except requests.RequestException:
            raise JackettError("Jackett isn't reachable.") from None
        if reply.status_code >= 400:
            raise JackettError(f"Jackett answered with error {reply.status_code}.")
        try:
            return len(ET.fromstring(reply.text).findall(".//indexer"))
        except ET.ParseError:
            raise JackettError("Jackett sent something other than a list.") from None
