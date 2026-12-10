#!/usr/bin/env python3
"""Exercise a fresh pwbm installation using only a local HTTP fixture."""
import argparse
import base64
import functools
import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true", help="diagnostic source test, not confinement evidence")
    args = parser.parse_args()
    evidence = Path("test-results").resolve()
    evidence.mkdir(exist_ok=True)
    result = {"passed": False, "mode": "native" if args.native else "strict-snap", "checks": []}
    try:
        with tempfile.TemporaryDirectory(prefix="pwbm-test-", dir=Path.home()) as tmp:
            root = Path(tmp)
            env = os.environ.copy()
            if args.native:
                source = Path(__file__).resolve().parents[1] / "snap/local"
                shutil.copytree(source, root / "snap/local")
                command = ["bash", str(root / "snap/local/pwbm")]
                server_command = ["python3", str(root / "snap/local/server.py")]
                env.pop("SNAP", None)
                env.pop("SNAP_USER_COMMON", None)
                data = root
            else:
                command = ["snap", "run", "pwbm"]
                server_command = ["snap", "run", "pwbm.server"]
                data = Path.home() / "snap/pwbm/common"
                # This test deliberately refuses to modify an existing archive.
                assert not (data / "pwbmurls.txt").exists() and not (data / "archive").exists(), "requires a fresh disposable installation"
            result["command"] = command

            def run(*arguments, expected=0):
                completed = subprocess.run(command + list(arguments), cwd=root, env=env,
                                           text=True, stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, timeout=60)
                with (evidence / "archive.log").open("a") as log:
                    log.write(completed.stdout)
                assert completed.returncode == expected, (arguments, completed.returncode, completed.stdout)
                return completed.stdout

            assert "Usage: pwbm" in run("--help")
            assert "Invalid URL" in run("not-a-url", expected=1)
            result["checks"].append("help and invalid URL rejection")
            fixture = root / "fixture"
            fixture.mkdir()
            (fixture / "page.html").write_text('<!doctype html><html><head><title>PWBM archive fixture</title><link rel="stylesheet" href="theme.css"></head><body><h1>Offline archive marker 81273</h1><img src="pixel.png"><script>window.unwantedScript=true;</script></body></html>')
            (fixture / "theme.css").write_text('h1 { color: rgb(17, 34, 51); }')
            (fixture / "pixel.png").write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j3ioAAAAASUVORK5CYII='))
            handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(fixture))
            origin = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=origin.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{origin.server_port}/page.html"
                assert "Added URL" in run(url)
                assert "Already in database" in run(url, expected=2)
                assert (data / "pwbmurls.txt").read_text().splitlines() == [url]
                result["checks"].append("add URL once and reject duplicate")
                assert "Success saving" in run()
            finally:
                origin.shutdown()
                origin.server_close()
                thread.join(timeout=5)
            archives = list((data / "archive").rglob("*-index.html"))
            assert len(archives) == 1, archives
            saved = archives[0].read_bytes()
            text = saved.decode()
            assert "Offline archive marker 81273" in text and "PWBM archive fixture" in text
            assert "data:image/png;base64," in text and 'src="pixel.png"' not in text
            assert "17, 34, 51" in text and 'href="theme.css"' not in text
            # Monolith preserves an empty script element and adds a blocking CSP.
            assert "unwantedScript" not in text and "script-src 'none'" in text
            shutil.copyfile(archives[0], evidence / "archived-page.html")
            result["archive_sha256"] = hashlib.sha256(saved).hexdigest()
            result["checks"].append("archive HTML with embedded CSS/image and removed scripts")
            assert "Error saving" in run(expected=1)
            assert archives[0].read_bytes() == saved, "failed capture damaged the existing archive"
            assert list((data / "archive").rglob("*-index.html")) == archives
            assert not list((data / "archive").rglob(".capture.*"))
            result["checks"].append("failed capture exits nonzero without empty files or damaging saved content")

            with (evidence / "server.log").open("w") as log:
                server = subprocess.Popen(server_command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 20
                    while True:
                        assert server.poll() is None, "archive server exited"
                        try:
                            with urllib.request.urlopen("http://127.0.0.1:8076/", timeout=1) as response:
                                index = response.read().decode()
                            break
                        except (urllib.error.URLError, TimeoutError):
                            if time.monotonic() >= deadline:
                                raise
                            time.sleep(0.2)
                    assert "Websites in your Personal Wayback Machine" in index
                    relative = archives[0].relative_to(data / "archive")
                    site = relative.parts[0]
                    for path, marker in [(site + "/", "Pages in your Personal Wayback Machine from site"),
                                         (str(relative.parent) + "/", "page.html")]:
                        with urllib.request.urlopen("http://127.0.0.1:8076/" + urllib.parse.quote(path), timeout=5) as response:
                            assert marker in response.read().decode()
                    with urllib.request.urlopen("http://127.0.0.1:8076/" + urllib.parse.quote(str(relative)), timeout=5) as response:
                        assert response.read() == saved, "served archive differs after origin shutdown"
                    result["checks"].append("browse site/page/date listings and serve exact saved bytes with origin offline")
                finally:
                    server.terminate()
                    try:
                        server.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
            result["passed"] = True
    finally:
        (evidence / "result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
