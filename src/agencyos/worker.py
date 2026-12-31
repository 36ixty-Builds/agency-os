"""Cloudflare Python Worker entrypoint for the FastAPI application."""

from workers import WorkerEntrypoint, asgi

from agencyos.app import app


class Default(WorkerEntrypoint):
    """Bind Cloudflare runtime secrets to the ASGI app for each request."""

    async def fetch(self, request):
        # All requests in an isolate share the same configured environment.
        app.state.worker_env = self.env
        return await asgi.fetch(app, request, self.env)
