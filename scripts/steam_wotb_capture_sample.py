#!/usr/bin/env python3
"""Capture named M1 screen samples for Steam WOTB recognition.

This script only captures screenshots. It does not click, type, log in, or
perform payment actions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


PAGE_TYPES = (
    "steam_library",
    "wotb_launching",
    "login_page",
    "loading_page",
    "lobby_page",
    "profile_page",
    "shop_page",
    "push_product_page",
    "product_popup",
    "product_detail_page",
    "news_popup",
    "task_popup",
    "payment_page",
    "human_verification_page",
    "training_room_page",
    "order_done",
    "unknown",
)

DXGI_CAPTURE_ATTEMPTS = 3
DXGI_CAPTURE_RETRY_DELAY_SECONDS = 0.10


def artifact_prefix(page_type: str) -> str:
    normalized = str(page_type or "").strip() or "unknown"
    if normalized == "unknown":
        return "raw_observation"
    return normalized


def enable_dpi_awareness() -> None:
    if platform.system().lower() != "windows":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            import ctypes

            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            return


@dataclass
class CaptureReport:
    ok: bool
    page_type: str
    image_path: str | None
    metadata_path: str | None
    capture_mode: str
    window_title: str | None
    window_rect: list[int] | None
    client_rect_in_window: list[int] | None
    blockers: list[str]
    captured_at: str
    os_name: str
    focus_window_elapsed_ms: float | None
    image_grab_elapsed_ms: float | None
    image_save_elapsed_ms: float | None
    metadata_write_elapsed_ms: float | None
    total_elapsed_ms: float | None


def _window_rect_from_hwnd(hwnd: int) -> list[int] | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32gui
    except Exception:
        return None
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    except Exception:
        return None
    return [int(left), int(top), int(right - left), int(bottom - top)]


def _client_rect_in_window_from_hwnd(hwnd: int) -> list[int] | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32gui
    except Exception:
        return None
    try:
        window_left, window_top, _right, _bottom = win32gui.GetWindowRect(hwnd)
        client_left, client_top, client_right, client_bottom = win32gui.GetClientRect(hwnd)
        screen_left, screen_top = win32gui.ClientToScreen(hwnd, (client_left, client_top))
        screen_right, screen_bottom = win32gui.ClientToScreen(hwnd, (client_right, client_bottom))
    except Exception:
        return None
    return [
        int(screen_left - window_left),
        int(screen_top - window_top),
        int(screen_right - screen_left),
        int(screen_bottom - screen_top),
    ]


def find_window(title_keyword: str) -> tuple[int, str] | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32gui
    except Exception:
        return None

    keyword = title_keyword.lower()
    matches: list[tuple[int, str]] = []

    def collect(hwnd: int, _: object) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd).strip()
        if not title or keyword not in title.lower():
            return
        matches.append((hwnd, title))

    win32gui.EnumWindows(collect, None)
    return matches[0] if matches else None


def focus_window(title_keyword: str) -> int | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import win32con
        import win32gui
    except Exception:
        return None

    match = find_window(title_keyword)
    if not match:
        return None
    hwnd, _title = match
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    win32gui.BringWindowToTop(hwnd)
    win32gui.SetWindowPos(
        hwnd,
        win32con.HWND_TOPMOST,
        0,
        0,
        0,
        0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
    )
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    win32gui.SetWindowPos(
        hwnd,
        win32con.HWND_NOTOPMOST,
        0,
        0,
        0,
        0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
    )
    return hwnd


def _dxgi_region(window_rect: list[int] | None) -> tuple[int, int, int, int] | None:
    if not window_rect:
        return None
    x, y, width, height = (int(value) for value in window_rect)
    if width <= 0 or height <= 0:
        raise RuntimeError(f"invalid capture rectangle: {window_rect}")
    return x, y, x + width, y + height


def _image_from_rgb_frame(frame):
    from PIL import Image

    return Image.fromarray(frame, "RGB")


class DxgiCaptureSession:
    """Own one DXGI camera for a runner lifetime and recover transient empty frames."""

    def __init__(self, *, retry_delay_seconds: float = DXGI_CAPTURE_RETRY_DELAY_SECONDS) -> None:
        self._camera = None
        self._retry_delay_seconds = float(retry_delay_seconds)

    def close(self) -> None:
        camera, self._camera = self._camera, None
        if camera is not None:
            try:
                camera.stop()
            except Exception:
                pass

    def _camera_or_create(self):
        if self._camera is not None:
            return self._camera
        try:
            import dxcam
        except Exception as exc:
            raise RuntimeError(f"DXGI desktop duplication unavailable: {exc}") from exc
        self._camera = dxcam.create(output_color="RGB")
        if self._camera is None:
            raise RuntimeError("DXGI desktop duplication did not provide a capture device")
        return self._camera

    def capture_image(self, window_rect: list[int] | None):
        if platform.system().lower() != "windows":
            raise RuntimeError("DXGI capture session is only available on Windows")
        region = _dxgi_region(window_rect)
        last_error: Exception | None = None
        for attempt in range(1, DXGI_CAPTURE_ATTEMPTS + 1):
            try:
                frame = self._camera_or_create().grab(region=region)
            except Exception as exc:
                last_error = exc
                self.close()
            else:
                if frame is not None:
                    return _image_from_rgb_frame(frame)
            if attempt < DXGI_CAPTURE_ATTEMPTS:
                time.sleep(self._retry_delay_seconds)
        self.close()
        if last_error is not None:
            raise RuntimeError(
                f"DXGI desktop duplication capture failed after {DXGI_CAPTURE_ATTEMPTS} attempts: {last_error}"
            ) from last_error
        raise RuntimeError(f"DXGI desktop duplication returned no current frame after {DXGI_CAPTURE_ATTEMPTS} attempts")


def capture_image(window_rect: list[int] | None, *, capture_session: DxgiCaptureSession | None = None):
    if platform.system().lower() == "windows":
        owns_session = capture_session is None
        session = capture_session or DxgiCaptureSession()
        try:
            return session.capture_image(window_rect)
        finally:
            if owns_session:
                session.close()

    try:
        from PIL import ImageGrab
    except Exception as exc:
        raise RuntimeError(f"PIL ImageGrab unavailable: {exc}") from exc

    if window_rect:
        x, y, width, height = window_rect
        return ImageGrab.grab(bbox=(x, y, x + width, y + height))
    return ImageGrab.grab()


STALE_FRAME_LOG_MARKERS = (
    "ScreensFlow::RequestToShowScreen",
    "Controller activated:",
    "Controller deactivated:",
    "LobbyBaseController destroyed:",
    "LoadResources begin",
    "MarketData: shop synchronized",
    "ShopManager: synchronize data",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _latest_game_log_snapshot() -> dict[str, object] | None:
    if platform.system().lower() != "windows":
        return None
    local_app_data = str(os.environ.get("LOCALAPPDATA") or "").strip()
    if not local_app_data:
        return None
    log_root = Path(local_app_data) / "wotblitz" / "DAVAProject"
    logs = sorted(log_root.glob("blitz-logs_*.txt"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not logs:
        return None
    path = logs[0]
    stat = path.stat()
    return {
        "path": str(path),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def _previous_capture_metadata(output_dir: Path, prefix: str) -> dict[str, object] | None:
    for path in sorted(output_dir.glob(f"{prefix}_*.json"), reverse=True):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(payload, dict) and payload.get("image_sha256"):
            return payload
    return None


def _game_log_transition_since(previous: dict[str, object], current: dict[str, object]) -> str | None:
    previous_path = str(previous.get("path") or "")
    current_path = str(current.get("path") or "")
    current_size = int(current.get("size") or 0)
    if not current_path or current_size <= 0:
        return None
    start = int(previous.get("size") or 0) if previous_path == current_path else 0
    if current_size <= start:
        return None
    start = max(start, current_size - 512 * 1024)
    try:
        with Path(current_path).open("rb") as handle:
            handle.seek(start)
            appended = handle.read(512 * 1024).decode("utf-8", errors="ignore")
    except Exception:
        return None
    return next((marker for marker in STALE_FRAME_LOG_MARKERS if marker in appended), None)


def _stale_frame_reason(
    output_dir: Path,
    prefix: str,
    image_sha256: str,
    game_log: dict[str, object] | None,
) -> str | None:
    previous = _previous_capture_metadata(output_dir, prefix)
    if not previous or not image_sha256 or previous.get("image_sha256") != image_sha256:
        return None
    previous_log = previous.get("game_log")
    if not isinstance(previous_log, dict) or not isinstance(game_log, dict):
        return None
    marker = _game_log_transition_since(previous_log, game_log)
    if not marker:
        return None
    return f"stale frame rejected: identical screenshot while game log advanced ({marker})"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Capture a named Steam/WOTB page sample.")
    parser.add_argument("--page-type", choices=PAGE_TYPES)
    parser.add_argument("--label", dest="page_type", choices=PAGE_TYPES, help="Alias for --page-type.")
    parser.add_argument("--output-dir", default="artifacts/steam_wotb_samples")
    parser.add_argument("--window-title-keyword", help="Optional window title keyword for window-only capture.")
    parser.add_argument("--note", default="", help="Optional human note saved in metadata.")
    args = parser.parse_args()
    if not args.page_type:
        parser.error("--page-type is required")
    return args


def capture_page_sample(
    *,
    page_type: str,
    output_dir: Path,
    window_title_keyword: str | None = None,
    note: str = "",
    capture_session: DxgiCaptureSession | None = None,
) -> dict[str, object]:
    total_started = time.perf_counter()
    enable_dpi_awareness()
    output_dir.mkdir(parents=True, exist_ok=True)

    blockers: list[str] = []
    window_title = None
    window_rect = None
    client_rect_in_window = None
    capture_mode = "fullscreen"
    focus_window_elapsed_ms: float | None = None
    image_grab_elapsed_ms: float | None = None
    image_save_elapsed_ms: float | None = None
    metadata_write_elapsed_ms: float | None = None

    if window_title_keyword:
        match = find_window(window_title_keyword)
        if match:
            _hwnd, window_title = match
            capture_mode = "window"
            focus_started = time.perf_counter()
            focused_hwnd = focus_window(window_title_keyword)
            focus_window_elapsed_ms = round((time.perf_counter() - focus_started) * 1000.0, 1)
            capture_hwnd = focused_hwnd or _hwnd
            window_rect = _window_rect_from_hwnd(capture_hwnd)
            client_rect_in_window = _client_rect_in_window_from_hwnd(capture_hwnd)
        else:
            blockers.append(f"No visible window matched title keyword: {window_title_keyword}")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    prefix = artifact_prefix(page_type)
    image_path = output_dir / f"{prefix}_{timestamp}.png"
    metadata_path = output_dir / f"{prefix}_{timestamp}.json"

    image_sha256 = ""
    game_log = _latest_game_log_snapshot()
    stale_frame_reason = None
    try:
        image_grab_started = time.perf_counter()
        image = capture_image(window_rect) if capture_session is None else capture_image(window_rect, capture_session=capture_session)
        image_grab_elapsed_ms = round((time.perf_counter() - image_grab_started) * 1000.0, 1)
        image_save_started = time.perf_counter()
        image.save(image_path)
        image_save_elapsed_ms = round((time.perf_counter() - image_save_started) * 1000.0, 1)
        image_sha256 = _sha256_file(image_path)
        stale_frame_reason = _stale_frame_reason(output_dir, prefix, image_sha256, game_log)
        if stale_frame_reason:
            blockers.append(stale_frame_reason)
        ok = stale_frame_reason is None
    except Exception as exc:
        blockers.append(str(exc))
        ok = False

    report = CaptureReport(
        ok=ok,
        page_type=page_type,
        image_path=str(image_path) if ok else None,
        metadata_path=str(metadata_path),
        capture_mode=capture_mode,
        window_title=window_title,
        window_rect=window_rect,
        client_rect_in_window=client_rect_in_window,
        blockers=blockers,
        captured_at=datetime.now(timezone.utc).isoformat(),
        os_name=platform.system(),
        focus_window_elapsed_ms=focus_window_elapsed_ms,
        image_grab_elapsed_ms=image_grab_elapsed_ms,
        image_save_elapsed_ms=image_save_elapsed_ms,
        metadata_write_elapsed_ms=None,
        total_elapsed_ms=None,
    )

    metadata = asdict(report)
    metadata["note"] = note
    metadata["artifact_prefix"] = prefix
    metadata["capture_backend"] = "dxgi_desktop_duplication" if platform.system().lower() == "windows" else "pil_imagegrab"
    metadata["image_sha256"] = image_sha256
    metadata["game_log"] = game_log
    metadata["stale_frame_detected"] = bool(stale_frame_reason)
    metadata_write_started = time.perf_counter()
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    metadata_write_elapsed_ms = round((time.perf_counter() - metadata_write_started) * 1000.0, 1)
    metadata["metadata_write_elapsed_ms"] = metadata_write_elapsed_ms
    metadata["total_elapsed_ms"] = round((time.perf_counter() - total_started) * 1000.0, 1)
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return metadata


def main() -> int:
    args = parse_args()
    metadata = capture_page_sample(
        page_type=args.page_type,
        output_dir=Path(args.output_dir),
        window_title_keyword=args.window_title_keyword,
        note=args.note,
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2))
    return 0 if bool(metadata.get("ok")) else 2


if __name__ == "__main__":
    raise SystemExit(main())
