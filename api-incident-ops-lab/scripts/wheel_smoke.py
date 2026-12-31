"""Run via verify_wheel.sh in an isolated installation on Linux."""

import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from playwright.sync_api import expect, sync_playwright

import app

TITLE = "Synthetic checkout timeout"


@contextmanager
def server():
    # Pass a bound socket to Uvicorn so another process cannot claim the port.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        process = subprocess.Popen(
            [sys.executable, "-I", "-m", "uvicorn", "app.main:app", "--fd", str(sock.fileno())],
            pass_fds=(sock.fileno(),),
            env={**os.environ, "INCIDENT_DATABASE_PATH": str(Path.cwd() / "demo.sqlite3")},
        )
        try:
            with httpx.Client(base_url=url, trust_env=False, timeout=3) as api:
                deadline = time.monotonic() + 20
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        response = api.get("/ready")
                        if response.is_success and response.json() == {"status": "ready"}:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.2)
                else:
                    raise RuntimeError(f"Readiness failed, exit code {process.poll()}")
                yield api
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def exercise(page, api):
    page.goto("/")
    expect(page.get_by_text("No incidents yet")).to_be_visible()
    page.get_by_role("link", name="New incident").click()
    page.fill("#title", "   ")
    page.fill("#description", "Synthetic timeout during checkout")
    page.fill("#affected_service", "demo")
    page.select_option("#severity", index=1)
    submit = page.get_by_role("button", name="Create incident")
    submit.click()
    expect(page.get_by_role("alert")).to_be_visible()
    page.fill("#title", TITLE)
    submit.click()
    expect(page.locator("h1")).to_have_text(TITLE)

    page.get_by_text("Reliability lab", exact=True).click()
    page.fill("#request_count", "3")
    page.get_by_role("button", name="Start simulation").click()
    comparison = page.locator('[aria-labelledby="comparison-heading"]')
    expect(comparison.locator("thead a")).to_have_count(2)
    expect(comparison.get_by_text("Completed", exact=True)).to_have_count(2, timeout=30000)
    expect(comparison.get_by_role("row", name="Successful requests").locator("td")).to_have_text(
        ["3", "3"]
    )
    runs = api.get("/api/v1/history").raise_for_status().json()["runs"]
    assert sorted(r["mode"] for r in runs) == ["naive", "resilient"]
    result = api.post(
        "/api/v1/simulations",
        json={
            "mode": "resilient",
            "request_count": 2,
            "config": {"fault": "server_error", "fault_every": 1, "max_attempts": 1},
        },
    ).raise_for_status()
    run = result.json()["run_id"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        report = api.get("/api/v1/history", params={"run_id": run}).raise_for_status().json()
        (row,) = report["runs"]
        if row["status"] == "completed":
            assert row["dead_letter"] == 2 and row["backlog"] == 0
            jobs = report["dead_letters"]
            assert len(jobs) == 2
            assert all(j["last_error"] == "server_error" and j["attempt_count"] == 1 for j in jobs)
            return run, jobs
        time.sleep(0.25)
    raise AssertionError(report)


def check_history(page, api, run, jobs):
    page.goto("/")
    expect(page.locator("#incident-list").get_by_text(TITLE)).to_be_visible()
    page.get_by_role("link", name="History", exact=True).click()
    page.get_by_label("Run ID").fill(str(run))
    error = page.get_by_label("Dead-letter error")
    apply = page.get_by_role("button", name="Apply")
    links = page.get_by_role("link", name="Job #")
    error.fill("timeout")
    apply.click()
    expect(links).to_have_count(0)
    error.fill("server_error")
    apply.click()
    expect(links).to_have_count(2)
    for job in jobs:
        expect(page.get_by_text(f"Job #{job['id']}", exact=True)).to_be_visible()
    job_id = jobs[0]["id"]
    page.get_by_text(f"Job #{job_id}", exact=True).click()
    trace = api.get(f"/api/v1/requests/{job_id}").raise_for_status().json()
    assert trace["run_id"] == run and trace["state"] == "dead_letter"
    expect(page.locator("h1")).to_have_text(f"Request #{job_id}")
    expect(page.get_by_text(trace["correlation_id"])).to_be_visible()
    expect(page.locator("tbody tr")).to_have_count(1)
    expect(page.locator("tbody tr")).to_contain_text("500")


def main():
    assert Path(app.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
    assert not Path.cwd().is_relative_to(Path(__file__).resolve().parents[2])
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        print(sys.version, browser.version, app.__file__, flush=True)
        with server() as api:
            page = browser.new_page(base_url=str(api.base_url))
            assets = set()
            page.on("response", lambda r: assets.add(r.url) if r.ok else None)
            run, jobs = exercise(page, api)
            for asset in ("vendor/bootstrap.min.css", "app.css", "recovery.js"):
                assert str(api.base_url.join(f"/static/{asset}")) in assets, asset
            check_history(page, api, run, jobs)
            page.close()
        assert Path("demo.sqlite3").is_file()
        with server() as api:
            check_history(browser.new_page(base_url=str(api.base_url)), api, run, jobs)
        browser.close()
    print("Installed wheel smoke passed")


if __name__ == "__main__":
    main()
