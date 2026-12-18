"""HTTP client for edge nodes."""

import httpx


class EdgeUnavailable(Exception):
    """Temporary: worth retrying."""


class EdgeRejected(Exception):
    """The node understood the request and refused it: retrying will not help."""


class EdgeClient:
    def __init__(self, base_url: str, timeout: float):
        self.http = httpx.AsyncClient(
            base_url=base_url, timeout=timeout,
            trust_env=False,  # nodes are internal, so never go through a proxy
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=50),
        )

    async def _call(self, method: str, path: str, **kwargs) -> dict:
        try:
            response = await self.http.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise EdgeUnavailable("Node did not answer in time") from exc
        except httpx.HTTPError as exc:
            raise EdgeUnavailable(f"Could not reach node: {type(exc).__name__}") from exc
        if response.status_code >= 500 or response.status_code in (408, 429):
            raise EdgeUnavailable(f"Node answered {response.status_code}")
        if response.is_error:
            raise EdgeRejected(f"Node refused the request ({response.status_code})")
        return response.json()

    async def push_config(self, node: str, config_id: int, version: int, content: dict,
                          checksum: str) -> dict:
        return await self._call(
            "PUT", f"/nodes/{node}/configs/{config_id}",
            json={"version": version, "content": content, "checksum": checksum},
        )

    async def state(self, node: str) -> dict:
        """Versions the node is actually running, keyed by configuration id."""
        return await self._call("GET", f"/nodes/{node}")

    async def set_mode(self, node: str, mode: str) -> None:
        await self._call("PUT", f"/control/nodes/{node}", json={"mode": mode})

    async def close(self) -> None:
        await self.http.aclose()
