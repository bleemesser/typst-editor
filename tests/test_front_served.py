from pathlib import Path

from backend.routers import frontend as frontend_routes

ROOT = Path(__file__).resolve().parent.parent


def test_sw_shell_entries_served(c):
    # B21 guard: every served shell file must resolve (a precache addAll rejects on 404).
    for name in ("", *sorted(frontend_routes.FRONT_FILES)):
        url = "/" + name
        assert c.get(url).status_code == 200, f"shell entry not served: {url}"
