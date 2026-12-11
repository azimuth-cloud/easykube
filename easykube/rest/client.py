import asyncio
import json
import logging

import httpx

from ..flow import AsyncExecutor, Flowable, SyncExecutor, flow  # noqa: TID252

logger = logging.getLogger(__name__)


class BaseClient(Flowable):
    """
    Base class for sync and async REST clients.
    """

    def __init__(self, /, json_encoder=None, **kwargs):
        super().__init__(**kwargs)
        self._json_encoder = json_encoder

    @flow
    def request(self, method, url, **kwargs):
        """
        Builds and sends a request, respecting any custom JSON encoder.
        """
        content = kwargs.get("content")
        json_obj = kwargs.pop("json", None)
        if content is None and json_obj is not None:
            kwargs["content"] = json.dumps(json_obj, default=self._json_encoder)
        return (yield super().request(method, url, **kwargs))

    @flow
    def send(self, request, **kwargs):
        """
        Sends the given request as part of a flow.
        """
        response = yield super().send(request, **kwargs)
        yield self.raise_for_status(response)
        return response

    @flow
    def raise_for_status(self, response):
        """
        Raise the relevant exception for the response, if required.
        """
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            # Make sure that the response is read while inside any required context
            # managers
            if self.is_async:
                yield exc.response.aread()
            else:
                yield exc.response.read()
            raise exc

    @flow
    def delete(self, url, **kwargs):
        """
        Sends a delete request.

        We override the delete from HTTPX in order to be able to send a request body.
        """
        return (yield self.request("DELETE", url, **kwargs))


class SyncClient(BaseClient, httpx.Client):
    """
    Class for a sync REST client.
    """

    __flow_executor__ = SyncExecutor()


class AsyncClient(BaseClient, httpx.AsyncClient):
    """
    Class for a REST client.
    """

    __flow_executor__ = AsyncExecutor()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._response_cleanup_tasks: set[asyncio.Task[None]] = set()

    async def _send_single_request(self, request: httpx.Request) -> httpx.Response:
        # Keep caller cancellation out of the transport because it can otherwise
        # surface as a spurious PoolTimeout.
        request_task = asyncio.create_task(super()._send_single_request(request))
        try:
            return await asyncio.shield(request_task)
        except asyncio.CancelledError:
            # The caller will never receive the response. Keep the cleanup task
            # alive until it can close the response and release the connection.
            cleanup_task = asyncio.create_task(
                self._close_undelivered_response(request_task)
            )
            self._response_cleanup_tasks.add(cleanup_task)
            cleanup_task.add_done_callback(self._response_cleanup_tasks.discard)
            raise

    async def _close_undelivered_response(
        self, request_task: asyncio.Task[httpx.Response]
    ) -> None:
        try:
            response = await request_task
            await response.aclose()
        except Exception:
            logger.debug("Error cleaning up a cancelled HTTP request", exc_info=True)
