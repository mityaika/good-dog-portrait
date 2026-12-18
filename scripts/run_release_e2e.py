"""Run the local review demo or its studio and checkout tests on a disposable stack."""

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import uvicorn
from alembic import command
from alembic.config import Config
from PIL import Image
from sqlalchemy import select
from starlette.staticfiles import StaticFiles

APPS = Path(__file__).resolve().parents[1] / "apps"
WEB = APPS / "web"
API = APPS / "api"
REPORT = WEB / "tmp" / "release" / "playwright-report"


class AngularFiles(StaticFiles):
    """Serve Angular routes on reload, without masking missing API routes or assets."""

    def get_path(self, scope):
        path = super().get_path(scope)
        if scope["path"].startswith(("/api/", "/assets/")) or Path(path).suffix:
            return path
        return "index.html"


def block_external_connections(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if host not in (None, "127.0.0.1", "::1", "localhost"):
        raise PermissionError("The release API cannot connect to external services")


def verify_photo_processing() -> None:
    """Check what the paid test order actually used, including files the UI never displays."""
    from app.database import SessionLocal
    from app.models import Order, Upload
    from app.services.storage import StorageService

    with SessionLocal() as db:
        upload = db.scalars(select(Upload).join(Upload.orders).where(Order.payment_status == "paid")).one()
        keys = [upload.source_path, upload.normalized_path, upload.face_crop_path]
        if upload.validation_status != "accepted" or not all(keys) or len(set(keys)) != 3:
            raise RuntimeError("Expected an accepted photo and distinct original, normalized and cropped images")
        storage = StorageService()
        for key in keys:
            with Image.open(storage.path_for(key)) as photo:
                photo.load()
                if key == upload.face_crop_path and photo.width != photo.height:
                    raise RuntimeError("Expected a square portrait reference crop")
    print("Verified the original photo, normalized image and crop on disk.")


def run_playwright(stack: Path, env: dict[str, str], origin: str, headed: bool) -> int:
    print(f"Running local checkout on {origin} with mock generation and fake Stripe.", flush=True)
    result = stack / "result.json"
    env.update(
        E2E_MANAGE_SERVERS="0", E2E_BASE_URL=origin, PLAYWRIGHT_HTML_OUTPUT_DIR=str(REPORT),
        PLAYWRIGHT_HTML_OPEN="never", PLAYWRIGHT_JSON_OUTPUT_FILE=str(result),
    )
    status = subprocess.run(
        [
            "node", WEB / "node_modules/playwright/cli.js", "test", f"--config={WEB / 'playwright.live.config.ts'}",
            "--project=mobile-chromium", "--timeout=90000", "--global-timeout=180000", "--forbid-only",
            "--reporter=list,html,json", f"--output={stack / 'results'}", r"(checkout|studio)-live\.spec\.ts$",
            *(["--headed"] if headed else []),
        ],
        cwd=stack, env=env,
    ).returncode
    if status:
        return status
    stats = json.loads(result.read_text(encoding="utf-8"))["stats"]
    if not stats["expected"] or stats["skipped"] or stats["flaky"]:
        raise RuntimeError("Release checkout tests must pass without skips or retries")
    verify_photo_processing()
    return 0


def run(stack: Path, listener: socket.socket, headed: bool, demo: bool) -> int:
    listener.bind(("127.0.0.1", 0))
    origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
    # Never inherit application credentials, remote test URLs, proxies or live-test flags.
    keep = {
        "PATH", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "SYSTEMROOT", "WINDIR",
        "COMSPEC", "PATHEXT", "DISPLAY", "XAUTHORITY", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
        "WAYLAND_DISPLAY", "LANG", "PLAYWRIGHT_BROWSERS_PATH",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env.update(TEMP=str(stack), TMP=str(stack), TMPDIR=str(stack), NG_CLI_ANALYTICS="false")
    dist = stack / "dist"
    subprocess.run(
        ["node", "node_modules/@angular/cli/bin/ng.js", "build", "--configuration=production", f"--output-path={dist}"],
        cwd=WEB, env=env, check=True,
    )

    sys.path.insert(0, str(API))
    sys.addaudithook(block_external_connections)
    os.environ.clear()
    os.environ.update(env)
    from app.config import settings

    settings.log_level = "ERROR"
    settings.web_base_url = settings.api_base_url = settings.public_site_url = origin
    settings.public_api_url = f"{origin}/api"
    settings.postgres_url = f"sqlite+pysqlite:///{(stack / 'release.db').as_posix()}"
    settings.local_storage_root = str(stack / "storage")
    if (
        settings.checkout_mode != "dev_stripe"
        or settings.openai_api_key or settings.stripe_secret_key or settings.s3_endpoint
        or not settings.mock_image_generation or settings.email_provider != "console"
    ):
        raise RuntimeError("Refusing to run against a non-isolated configuration")
    migrations = Config()
    migrations.set_main_option("script_location", str(API / "alembic"))
    command.upgrade(migrations, "head")

    from app.database import engine
    from app.main import app

    app.mount("/", AngularFiles(directory=dist / "browser"))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, timeout_graceful_shutdown=5))
    thread = Thread(target=server.run, args=([listener],), daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("The isolated API failed to start")
            time.sleep(0.05)
        if demo:
            print(f"Open {origin} in your browser. Use sample data only.", flush=True)
            print("Image generation and checkout are simulated. Press Enter to stop.", flush=True)
            try:
                input()
            except (KeyboardInterrupt, EOFError):
                pass
            return 0
        return run_playwright(stack, env, origin, headed)
    finally:
        server.should_exit = True
        thread.join()
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--headed", action="store_true", help="Show Chromium during the test")
    parser.add_argument("--demo", action="store_true", help="Serve the local demo without starting browser tests")
    args = parser.parse_args()
    # Keep trace archive paths short on Windows, even when TEMP includes a long sandbox identifier.
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=REPORT.parent) as directory, socket.socket() as listener:
        sys.exit(run(Path(directory), listener, args.headed, args.demo))
