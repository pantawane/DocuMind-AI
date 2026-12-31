"""Windows Docker Engine lifecycle. No shared volumes or application mounts."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

from .local import (ADMIN, CA, DB, HERE, OWNER, RUNTIME, STATE, bootstrap, connect,
                    marker, password, require, versions)

PROJECT = "documind-acceptance"
NAME = PROJECT + "-pg"
DOCKER = ["docker", "--host", "npipe:////./pipe/docker_engine"]


def docker(*args):
    return subprocess.check_output([*DOCKER, *args], cwd=HERE, text=True).strip()


def generate():
    openssl = shutil.which("openssl") or r"C:\Program Files\Git\usr\bin\openssl.exe"
    require(Path(openssl).is_file(), "Install OpenSSL 3 or Git for Windows")
    STATE.mkdir(mode=0o700)
    server = STATE / "server"
    server.mkdir(mode=0o700)
    (STATE / "id").write_text(secrets.token_hex(16), "ascii")
    for path in (server / "admin", STATE / OWNER, STATE / RUNTIME):
        path.write_text(secrets.token_hex(24), "ascii")

    def run(*args):
        subprocess.run([openssl, *args], check=True, cwd=STATE)

    with tempfile.TemporaryDirectory(dir=STATE) as temp:
        key = Path(temp) / "ca.key"
        csr = Path(temp) / "server.csr"
        ext = Path(temp) / "server.ext"
        ext.write_text("subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n"
                       "basicConstraints=critical,CA:FALSE\n", "ascii")
        opts = ("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                "-noenc", "-sha256")
        run(*opts, "-x509", "-days", "7", "-subj", "/CN=DocuMind test CA",
            "-addext", "basicConstraints=critical,CA:TRUE", "-keyout", key, "-out", CA)
        run(*opts, "-subj", "/CN=127.0.0.1", "-keyout", server / "server.key", "-out", csr)
        run("x509", "-req", "-in", csr, "-CA", CA, "-CAkey", key, "-set_serial", "1",
            "-days", "7", "-extfile", ext, "-out", server / "server.crt")


def container():
    info = json.loads(docker("container", "inspect", NAME))[0]
    labels = info["Config"]["Labels"]
    require(labels.get("com.docker.compose.project") == PROJECT
            and labels.get("com.docker.compose.service") == "postgres"
            and labels.get("documind.disposable") == marker()
            and f"POSTGRES_USER={ADMIN}" in info["Config"]["Env"]
            and f"POSTGRES_DB={DB}" in info["Config"]["Env"]
            and info["HostConfig"]["PortBindings"] == {
                "5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "55437"}]}
            and "/var/lib/postgresql/data" in info["HostConfig"]["Tmpfs"],
            "Refusing unrelated Docker resources")
    return info


def start():
    require(not STATE.exists(), "Existing test state. Use inspect or clean first.")
    require(not docker("ps", "-aq", "--filter", "name=^/" + NAME + "$")
            and not docker("ps", "-aq", "--filter", "label=com.docker.compose.project=" + PROJECT)
            and not docker("network", "ls", "-q", "--filter", "name=^" + PROJECT + "_default$"),
            "Container or Compose project already exists")
    generate()
    subprocess.run([*DOCKER, "compose", "-p", PROJECT, "-f", "compose.yaml", "up",
                    "--no-recreate", "--wait", "--wait-timeout", "90", "postgres"],
                   cwd=HERE, env=dict(os.environ, DM_TEST_ID=marker()), check=True)
    container()
    bootstrap()
    with connect() as conn:
        print("Verified local TLS, PostgreSQL and vector:", versions(conn)[:3])
    with connect(RUNTIME):
        print("Runtime login verified")


def socket_client(cid, role, *args):
    # Only for interactive inspection and lifecycle verification inside the
    # checked container. The PostgreSQL Unix socket requires SCRAM.
    tty = ["-t"] if not args and sys.stdin.isatty() else []
    return subprocess.run(
        [*DOCKER, "exec", "-i", *tty, "-e", "PGPASSWORD",
         "-e", "PGOPTIONS=-cdefault_transaction_read_only=on", cid,
         "psql", "-X", "-w", "-v", "ON_ERROR_STOP=1", "-U", role, "-d", DB, *args],
        env=dict(os.environ, PGPASSWORD=password(role)), check=True, text=True,
        stdout=subprocess.PIPE if args else None,
    )


def psql():
    info = container()
    with connect():
        pass
    socket_client(info["Id"], OWNER)


def clean():
    marker()
    if docker("ps", "-aq", "--filter", "name=^/" + NAME + "$"):
        info = container()
        if info["State"]["Running"]:
            # Validate even after TLS certificate expiry without changing TLS settings.
            identity = socket_client(info["Id"], ADMIN, "-Atc",
                "SELECT current_database(),current_user,current_setting('cluster_name')")
            require(identity.stdout.strip() == f"{DB}|{ADMIN}|dm_{marker()}",
                    "Refusing to remove unexpected database")
        # Use immutable IDs. Never run project-wide prune or remove volumes.
        docker("container", "rm", "-f", info["Id"])
    if docker("network", "ls", "-q", "--filter", "name=^" + PROJECT + "_default$"):
        network = json.loads(docker("network", "inspect", PROJECT + "_default"))[0]
        require(network["Labels"].get("com.docker.compose.project") == PROJECT
                and network["Labels"].get("documind.disposable") == marker()
                and not network["Containers"], "Refusing unrelated network")
        docker("network", "rm", network["Id"])
    require(STATE.resolve() == HERE / ".state", "Unexpected state path")
    for name in ("server/admin", "server/server.key", "server/server.crt", OWNER, RUNTIME, "ca.crt"):
        (STATE / name).unlink(missing_ok=True)
    (STATE / "server").rmdir()
    (STATE / "id").unlink()
    STATE.rmdir()
    print("Removed the isolated cluster and test credentials.")
