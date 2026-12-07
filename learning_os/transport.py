"""Deliver private v1 HTTP requests to the co-located teaching ASGI application."""

import asyncio
import httpx


class TeachingTransport(httpx.BaseTransport):
    def handle_request(self, request):
        from teaching.api import app

        async def dispatch():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app)
            ) as client:
                response = await client.request(
                    request.method, request.url, headers=request.headers, content=body
                )
                return httpx.Response(
                    response.status_code,
                    headers=response.headers,
                    content=response.content,
                )

        body = request.read()
        return asyncio.run(dispatch())
