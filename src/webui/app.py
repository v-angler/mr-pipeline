"""FastAPI application factory for the local pipeline WebUI."""

from __future__ import annotations

import shutil
import socket
import subprocess
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .routes import router
from .services import create_job_coordinator, database_info


def create_app(
    project_root: Path | None = None,
    *,
    start_datasette: bool = True,
    datasette_port: int = 8001,
) -> FastAPI:
    """Create the local WebUI application."""
    package_dir = Path(__file__).resolve().parent
    root = project_root or package_dir.parents[1]

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.job_coordinator = create_job_coordinator(root)
        app.state.job_coordinator.start()
        if start_datasette:
            app.state.datasette_status = app.state.ensure_datasette()
        try:
            yield
        finally:
            app.state.job_coordinator.stop()
            process = app.state.datasette_process
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()

    app = FastAPI(title="MR Pipeline WebUI", lifespan=lifespan)
    app.state.project_root = root
    app.state.templates = Jinja2Templates(directory=str(package_dir / "templates"))
    app.state.datasette_process = None
    app.state.datasette_port = datasette_port
    app.state.datasette_status = "not_started"
    app.state.ensure_datasette = _datasette_starter(
        root,
        port=datasette_port,
        enabled=start_datasette,
        set_process=lambda process: setattr(app.state, "datasette_process", process),
    )

    app.mount(
        "/static",
        StaticFiles(directory=str(package_dir / "static")),
        name="static",
    )
    app.include_router(router)
    return app


def _datasette_starter(
    project_root: Path,
    *,
    port: int,
    enabled: bool,
    set_process: Callable[[subprocess.Popen], None],
) -> Callable[[], str]:
    """Return a function that starts Datasette when possible."""

    def start() -> str:
        if not enabled:
            return "disabled"
        if _port_is_open("127.0.0.1", port):
            return "running"
        if shutil.which("datasette") is None:
            return "missing_command"

        info = database_info(project_root)
        if not info["database_exists"]:
            return "missing_database"

        process = subprocess.Popen(
            [
                "datasette",
                str(info["database_path"]),
                "-h",
                "127.0.0.1",
                "-p",
                str(port),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        set_process(process)
        return "starting" if process.poll() is None else "failed"

    return start


def _port_is_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((host, port)) == 0


app = create_app()
