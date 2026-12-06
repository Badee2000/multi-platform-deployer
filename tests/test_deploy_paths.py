"""Mocked tests for the real deploy paths. No platform CLI or API is ever called."""

import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from multi_platform_deployer.deployers import (
    HerokuDeployer,
    RailwayDeployer,
    RenderDeployer,
    VercelDeployer,
)
from multi_platform_deployer.deployers import base as base_module
from multi_platform_deployer.deployers import render as render_module

SECRET = "tok-secret-123"


def _cp(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class FakeCli:
    """Records every command and answers from a table keyed by the joined command."""

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def __call__(self, argv, cwd=None, env=None, check=False, timeout=None):
        self.calls.append({"argv": list(argv), "env": env, "timeout": timeout})
        return self.responses.get(" ".join(argv), _cp())

    @property
    def commands(self):
        return [" ".join(c["argv"]) for c in self.calls]


@pytest.fixture
def fake_cli(monkeypatch):
    """Replace subprocess execution and executable lookup with a recorder."""
    cli = FakeCli()
    monkeypatch.setattr(base_module, "run_command", cli)
    monkeypatch.setattr(shutil, "which", lambda name: name)
    return cli


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text or ("{}" if payload is None else "")
        self.content = self.text.encode() or b"x"

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


# --- shared runner -----------------------------------------------------------


def test_each_step_gets_only_its_own_platform_token(tmp_path, fake_cli, monkeypatch):
    for name in (
        "RENDER_API_KEY",
        "VERCEL_TOKEN",
        "RAILWAY_TOKEN",
        "RAILWAY_API_TOKEN",
        "HEROKU_API_KEY",
    ):
        monkeypatch.setenv(name, "value-of-" + name)
    deployer = VercelDeployer(str(tmp_path))

    assert deployer._run_step(["git", "status"]) == ""
    assert deployer._run_step(["vercel", "deploy"], env={"VERCEL_TOKEN": SECRET}) == ""

    git_env, vercel_env = (call["env"] for call in fake_cli.calls)
    assert all(value is None for value in git_env.values())
    assert vercel_env["VERCEL_TOKEN"] == SECRET
    assert vercel_env["RENDER_API_KEY"] is None
    assert vercel_env["RAILWAY_TOKEN"] is None
    assert vercel_env["HEROKU_API_KEY"] is None


def test_run_step_dry_run_executes_nothing(tmp_path, fake_cli):
    deployer = VercelDeployer(str(tmp_path), dry_run=True)
    assert deployer._run_step(["vercel", "deploy"]) == ""
    assert fake_cli.calls == []


def test_run_step_missing_executable_returns_none(tmp_path, fake_cli, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    deployer = VercelDeployer(str(tmp_path))
    assert deployer._run_step(["vercel", "deploy"]) is None
    assert fake_cli.calls == []


def test_run_step_timeout_returns_none(tmp_path, monkeypatch, caplog):
    def boom(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="vercel", timeout=5)

    monkeypatch.setattr(base_module, "run_command", boom)
    monkeypatch.setattr(shutil, "which", lambda name: name)
    deployer = VercelDeployer(str(tmp_path))
    with caplog.at_level("ERROR"):
        assert deployer._run_step(["vercel", "deploy"], timeout=5) is None
    assert "Timed out" in caplog.text


def test_run_step_redacts_secret_from_failure_output(tmp_path, fake_cli, caplog):
    fake_cli.responses["vercel deploy"] = _cp(
        stderr=f"auth failed for {SECRET}", returncode=1
    )
    deployer = VercelDeployer(str(tmp_path))
    with caplog.at_level("ERROR"):
        assert deployer._run_step(["vercel", "deploy"], secrets=[SECRET]) is None
    assert SECRET not in caplog.text
    assert "***" in caplog.text


# --- Vercel ------------------------------------------------------------------


def test_vercel_deploy_success_reports_url_and_passes_token_in_env(
    tmp_path, fake_cli, monkeypatch
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    fake_cli.responses["vercel deploy --prod --yes"] = _cp(
        stdout="Inspect: https://vercel.com/x\nhttps://app-abc.vercel.app\n"
    )
    deployer = VercelDeployer(str(tmp_path))

    assert deployer.deploy() is True
    assert deployer.deployed_url == "https://app-abc.vercel.app"
    call = fake_cli.calls[0]
    assert call["env"]["VERCEL_TOKEN"] == SECRET
    assert SECRET not in " ".join(call["argv"])


def test_vercel_deploy_failure_returns_false_and_hides_token(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    fake_cli.responses["vercel deploy --prod --yes"] = _cp(
        stderr=f"invalid {SECRET}", returncode=1
    )
    deployer = VercelDeployer(str(tmp_path))

    with caplog.at_level("ERROR"):
        assert deployer.deploy() is False
    assert deployer.deployed_url is None
    assert SECRET not in caplog.text


def test_vercel_missing_token_never_runs_cli(tmp_path, fake_cli, monkeypatch):
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)
    assert VercelDeployer(str(tmp_path)).deploy() is False
    assert fake_cli.calls == []


def test_vercel_dry_run_runs_nothing(tmp_path, fake_cli, monkeypatch):
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)
    assert VercelDeployer(str(tmp_path), dry_run=True).deploy() is True
    assert fake_cli.calls == []


def test_vercel_snapshot_rollback_redeploys_with_token_in_env_only(
    tmp_path, fake_cli, monkeypatch
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    fake_cli.responses["vercel deploy --prod --yes"] = _cp(
        stdout="https://app-old.vercel.app\n"
    )

    assert VercelDeployer(str(tmp_path)).rollback({"platform": "vercel"}) is True
    assert fake_cli.commands == ["vercel deploy --prod --yes"]
    assert fake_cli.calls[0]["env"]["VERCEL_TOKEN"] == SECRET
    assert SECRET not in fake_cli.commands[0]


@pytest.mark.parametrize(
    "entry",
    [
        "app.py",
        "main.py",
        "wsgi.py",
        "asgi.py",
        "server.py",
        "index.py",
        "manage.py",
        "api/index.py",
        "src/main.py",
        "app/main.py",
    ],
)
def test_vercel_accepts_every_documented_python_entrypoint(tmp_path, fake_cli, entry):
    path = tmp_path / entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("flask\n", encoding="utf-8")

    assert VercelDeployer(str(tmp_path)).validate() is True


def test_vercel_rejects_project_without_entrypoint(tmp_path, fake_cli):
    (tmp_path / "requirements.txt").write_text("flask\n", encoding="utf-8")
    (tmp_path / "helpers.py").write_text("x = 1\n", encoding="utf-8")

    assert VercelDeployer(str(tmp_path)).validate() is False


def _django_project(tmp_path, settings, folder="config"):
    (tmp_path / "manage.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("Django==6.1.2\n", encoding="utf-8")
    package = tmp_path / folder if folder else tmp_path
    package.mkdir(exist_ok=True)
    (package / "settings.py").write_text(settings, encoding="utf-8")


@pytest.mark.parametrize("folder", ["config", ""])
def test_vercel_rejects_static_root_without_staticfiles_app(tmp_path, fake_cli, folder):
    _django_project(
        tmp_path,
        'STATIC_ROOT = BASE_DIR / "staticfiles"\nINSTALLED_APPS = []\n',
        folder,
    )

    assert VercelDeployer(str(tmp_path)).validate() is False


def test_vercel_accepts_static_root_with_staticfiles_app(tmp_path, fake_cli):
    _django_project(
        tmp_path,
        'STATIC_ROOT = "staticfiles"\n'
        'INSTALLED_APPS = ["django.contrib.staticfiles"]\n',
    )

    assert VercelDeployer(str(tmp_path)).validate() is True


def test_vercel_accepts_django_without_static_root(tmp_path, fake_cli):
    _django_project(tmp_path, "INSTALLED_APPS = []\n")

    assert VercelDeployer(str(tmp_path)).validate() is True


def test_vercel_ignores_commented_static_root(tmp_path, fake_cli):
    _django_project(tmp_path, '# STATIC_ROOT = "staticfiles"\nINSTALLED_APPS = []\n')

    assert VercelDeployer(str(tmp_path)).validate() is True


def test_vercel_staticfiles_check_is_only_logged_for_django_projects(
    tmp_path, fake_cli, caplog
):
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("fastapi\n", encoding="utf-8")

    with caplog.at_level("INFO"):
        assert VercelDeployer(str(tmp_path)).validate() is True
    assert "collectstatic" not in caplog.text


def test_staticfiles_check_does_not_apply_to_render(tmp_path, fake_cli):
    _django_project(tmp_path, 'STATIC_ROOT = "staticfiles"\nINSTALLED_APPS = []\n')

    assert RenderDeployer(str(tmp_path)).validate() is True


def test_vercel_does_not_generate_legacy_config(tmp_path, fake_cli):
    assert VercelDeployer(str(tmp_path)).prepare() is True
    assert not (tmp_path / "vercel.json").exists()


def test_vercel_leaves_existing_config_untouched(tmp_path, fake_cli):
    (tmp_path / "vercel.json").write_text('{"custom": true}', encoding="utf-8")

    assert VercelDeployer(str(tmp_path)).prepare() is True
    assert (tmp_path / "vercel.json").read_text(encoding="utf-8") == '{"custom": true}'


# --- Railway -----------------------------------------------------------------


def test_railway_deploy_success(tmp_path, fake_cli, monkeypatch):
    monkeypatch.setenv("RAILWAY_TOKEN", SECRET)
    deployer = RailwayDeployer(str(tmp_path))

    assert deployer.deploy() is True
    assert fake_cli.commands == ["railway up --ci"]
    assert fake_cli.calls[0]["env"]["RAILWAY_TOKEN"] == SECRET


def test_railway_removes_account_token_so_cli_does_not_reject_the_run(
    tmp_path, fake_cli, monkeypatch
):
    """Railway errors when RAILWAY_TOKEN and RAILWAY_API_TOKEN are both set."""
    monkeypatch.setenv("RAILWAY_TOKEN", SECRET)

    assert RailwayDeployer(str(tmp_path)).deploy() is True
    env = fake_cli.calls[0]["env"]
    assert "RAILWAY_API_TOKEN" in env and env["RAILWAY_API_TOKEN"] is None


def test_railway_passes_project_environment_and_service_flags(
    tmp_path, fake_cli, monkeypatch
):
    monkeypatch.setenv("RAILWAY_TOKEN", SECRET)
    config = {
        "railway_project": "prj-1",
        "railway_environment": "production",
        "railway_service": "web",
    }

    assert RailwayDeployer(str(tmp_path), config).deploy() is True
    assert fake_cli.commands == [
        "railway up --ci --project prj-1 --environment production --service web"
    ]
    assert SECRET not in fake_cli.commands[0]


@pytest.mark.parametrize(
    "key", ["railway_project", "railway_environment", "railway_service"]
)
def test_railway_refuses_config_values_that_look_like_options(
    tmp_path, fake_cli, monkeypatch, key
):
    monkeypatch.setenv("RAILWAY_TOKEN", SECRET)

    assert RailwayDeployer(str(tmp_path), {key: "--help"}).deploy() is False
    assert fake_cli.calls == []


def test_railway_does_not_generate_config_without_start_command(tmp_path, fake_cli):
    assert RailwayDeployer(str(tmp_path)).prepare() is True
    assert not (tmp_path / "railway.json").exists()


def test_railway_generates_config_from_start_command_only(tmp_path, fake_cli):
    deployer = RailwayDeployer(str(tmp_path), {"start_command": "gunicorn wsgi:app"})

    assert deployer.prepare() is True
    text = (tmp_path / "railway.json").read_text(encoding="utf-8")
    assert "gunicorn wsgi:app" in text
    assert "python app.py" not in text


def test_railway_keeps_existing_config(tmp_path, fake_cli):
    (tmp_path / "railway.json").write_text('{"custom": true}', encoding="utf-8")

    assert RailwayDeployer(str(tmp_path), {"start_command": "x"}).prepare() is True
    assert (tmp_path / "railway.json").read_text(encoding="utf-8") == '{"custom": true}'


def test_railway_missing_token_never_runs_cli(tmp_path, fake_cli, monkeypatch):
    monkeypatch.delenv("RAILWAY_TOKEN", raising=False)
    assert RailwayDeployer(str(tmp_path)).deploy() is False
    assert fake_cli.calls == []


# --- Heroku ------------------------------------------------------------------


def test_heroku_refuses_uncommitted_changes(tmp_path, fake_cli, monkeypatch):
    monkeypatch.setenv("HEROKU_API_KEY", SECRET)
    fake_cli.responses["git status --porcelain"] = _cp(stdout=" M app.py\n")
    deployer = HerokuDeployer(str(tmp_path))

    assert deployer.deploy() is False
    assert not any(" push " in f" {c} " for c in fake_cli.commands)


def _push_call(fake_cli):
    pushes = [c for c in fake_cli.calls if "push" in c["argv"]]
    assert len(pushes) == 1
    return pushes[0]


HEROKU_REMOTE = "git remote get-url heroku"


def _heroku_remote(fake_cli, url="https://git.heroku.com/my-app.git"):
    fake_cli.responses[HEROKU_REMOTE] = _cp(stdout=url + "\n")


def test_heroku_pushes_head_to_main_when_clean(tmp_path, fake_cli, monkeypatch):
    monkeypatch.setenv("HEROKU_API_KEY", SECRET)
    _heroku_remote(fake_cli)
    deployer = HerokuDeployer(str(tmp_path))

    assert deployer.deploy() is True
    argv = _push_call(fake_cli)["argv"]
    assert argv[-3:] == ["push", "heroku", "HEAD:main"]


def test_heroku_push_authenticates_through_environment_not_argv(
    tmp_path, fake_cli, monkeypatch
):
    """git push must not depend on 'heroku login'; the key travels only in the environment."""
    monkeypatch.setenv("HEROKU_API_KEY", SECRET)
    _heroku_remote(fake_cli)

    assert HerokuDeployer(str(tmp_path)).deploy() is True
    call = _push_call(fake_cli)
    assert SECRET not in " ".join(call["argv"])
    assert call["env"]["HEROKU_API_KEY"] == SECRET
    assert call["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert call["argv"][1:3] == ["-c", "credential.helper="]
    scoped = call["argv"][4]
    assert scoped.startswith("credential.https://git.heroku.com.helper=")
    assert '"$HEROKU_API_KEY"' in scoped


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/my-app.git",
        "https://git.heroku.com.evil.example/my-app.git",
        "https://git.heroku.com@evil.example/my-app.git",
        "git@heroku.com:my-app.git",
        "",
    ],
)
def test_heroku_never_pushes_the_key_to_another_remote(
    tmp_path, fake_cli, monkeypatch, url
):
    monkeypatch.setenv("HEROKU_API_KEY", SECRET)
    _heroku_remote(fake_cli, url)

    assert HerokuDeployer(str(tmp_path)).deploy() is False
    assert not any(" push " in f" {c} " for c in fake_cli.commands)


def test_heroku_stops_when_the_heroku_remote_is_missing(
    tmp_path, fake_cli, monkeypatch
):
    monkeypatch.setenv("HEROKU_API_KEY", SECRET)
    fake_cli.responses[HEROKU_REMOTE] = _cp(stderr="no such remote", returncode=2)

    assert HerokuDeployer(str(tmp_path)).deploy() is False
    assert not any(" push " in f" {c} " for c in fake_cli.commands)


def test_heroku_does_not_invent_a_procfile(tmp_path, fake_cli, monkeypatch):
    deployer = HerokuDeployer(str(tmp_path))

    assert deployer.validate() is False
    assert deployer.prepare() is True
    assert not (tmp_path / "Procfile").exists()


def test_heroku_creates_procfile_only_from_start_command(tmp_path, fake_cli):
    (tmp_path / "requirements.txt").write_text("flask\n", encoding="utf-8")
    deployer = HerokuDeployer(str(tmp_path), {"start_command": "gunicorn wsgi:app"})

    assert deployer.validate() is True
    assert deployer.prepare() is True
    assert (tmp_path / "Procfile").read_text(
        encoding="utf-8"
    ) == "web: gunicorn wsgi:app\n"


def test_heroku_auth_failure_stops_before_push(tmp_path, fake_cli, monkeypatch):
    monkeypatch.setenv("HEROKU_API_KEY", SECRET)
    fake_cli.responses["heroku auth:whoami"] = _cp(stderr="unauthorized", returncode=1)
    deployer = HerokuDeployer(str(tmp_path))

    assert deployer.deploy() is False
    assert fake_cli.commands == ["heroku auth:whoami"]


# --- Render (REST API) -------------------------------------------------------


def _render_git_responses(
    fake_cli, status="", unpushed="0\n", remote="git@github.com:acme/app.git\n"
):
    fake_cli.responses["git status --porcelain"] = _cp(stdout=status)
    fake_cli.responses["git rev-list --count @{u}..HEAD"] = _cp(stdout=unpushed)
    fake_cli.responses["git remote get-url origin"] = _cp(stdout=remote)
    fake_cli.responses["git rev-parse --abbrev-ref HEAD"] = _cp(stdout="main\n")


@pytest.fixture
def fake_http(monkeypatch):
    calls = []
    queue = []

    def request(method, url, headers=None, json=None, timeout=None):
        calls.append({"method": method, "url": url, "headers": headers, "json": json})
        return queue.pop(0)

    monkeypatch.setattr(render_module.requests, "request", request)
    return {"calls": calls, "queue": queue}


def test_render_refuses_uncommitted_changes(tmp_path, fake_cli, fake_http, monkeypatch):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli, status=" M app.py\n")

    assert RenderDeployer(str(tmp_path)).deploy() is False
    assert fake_http["calls"] == []


def test_render_ignores_its_own_state_folder(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli, status="?? .deployment/\n")
    fake_http["queue"].extend([FakeResponse(201, {}), FakeResponse(200, {})])

    assert (
        RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"}).deploy() is True
    )


def test_render_still_refuses_real_changes_next_to_state_folder(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli, status="?? .deployment/\n M app.py\n")

    assert (
        RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"}).deploy() is False
    )
    assert fake_http["calls"] == []


def test_render_refuses_unpushed_commits(tmp_path, fake_cli, fake_http, monkeypatch):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli, unpushed="2\n")

    assert RenderDeployer(str(tmp_path)).deploy() is False
    assert fake_http["calls"] == []


def test_render_creates_service_and_reports_url(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)
    fake_http["queue"].append(
        FakeResponse(
            201,
            {
                "service": {
                    "id": "srv-1",
                    "serviceDetails": {"url": "https://app.onrender.com"},
                }
            },
        )
    )
    deployer = RenderDeployer(
        str(tmp_path), {"app_name": "My App", "start_command": "gunicorn app:app"}
    )

    assert deployer.deploy() is True
    assert deployer.deployed_url == "https://app.onrender.com"
    call = fake_http["calls"][0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/services")
    assert call["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert call["json"]["repo"] == "https://github.com/acme/app"
    assert call["json"]["ownerId"] == "own-1"
    assert call["json"]["name"] == "my-app"
    assert call["json"]["autoDeployTrigger"] == "commit"
    assert call["json"]["serviceDetails"]["runtime"] == "python"
    assert (
        call["json"]["serviceDetails"]["envSpecificDetails"]["startCommand"]
        == "gunicorn app:app"
    )


def test_render_sends_django_start_command_unchanged(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)
    fake_http["queue"].append(
        FakeResponse(
            201,
            {
                "service": {
                    "id": "srv-2",
                    "serviceDetails": {"url": "https://shop.onrender.com"},
                }
            },
        )
    )
    start_command = "gunicorn shop.wsgi:application"
    deployer = RenderDeployer(
        str(tmp_path), {"app_name": "shop", "start_command": start_command}
    )

    assert deployer.deploy() is True
    assert deployer.deployed_url == "https://shop.onrender.com"
    payload = fake_http["calls"][0]["json"]
    assert (
        payload["serviceDetails"]["envSpecificDetails"]["startCommand"] == start_command
    )
    assert payload["serviceDetails"]["runtime"] == "python"


def test_render_refuses_to_create_without_start_command(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)

    with caplog.at_level("ERROR"):
        assert RenderDeployer(str(tmp_path)).deploy() is False
    assert fake_http["calls"] == []
    assert "start_command" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_render_treats_blank_start_command_as_missing(
    tmp_path, fake_cli, fake_http, monkeypatch, blank
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)

    assert RenderDeployer(str(tmp_path), {"start_command": blank}).deploy() is False
    assert fake_http["calls"] == []


@pytest.mark.parametrize(
    "command",
    ["python app.py", "flask run", "python manage.py runserver 0.0.0.0:$PORT"],
)
def test_render_warns_about_dev_server_but_respects_choice(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog, command
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)
    fake_http["queue"].append(FakeResponse(201, {"service": {"id": "srv-1"}}))

    with caplog.at_level("WARNING"):
        assert (
            RenderDeployer(str(tmp_path), {"start_command": command}).deploy() is True
        )
    assert "development server" in caplog.text
    assert (
        fake_http["calls"][0]["json"]["serviceDetails"]["envSpecificDetails"][
            "startCommand"
        ]
        == command
    )


def test_render_production_command_gets_no_warning(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)
    fake_http["queue"].append(FakeResponse(201, {"service": {"id": "srv-1"}}))

    with caplog.at_level("WARNING"):
        deployer = RenderDeployer(str(tmp_path), {"start_command": "gunicorn wsgi:app"})
        assert deployer.deploy() is True
    assert "development server" not in caplog.text


def test_render_redeploy_does_not_need_start_command(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    fake_http["queue"].extend([FakeResponse(201, {}), FakeResponse(200, {})])

    assert (
        RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"}).deploy() is True
    )


def test_render_dry_run_warns_when_start_command_missing(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    monkeypatch.delenv("RENDER_OWNER_ID", raising=False)

    with caplog.at_level("WARNING"):
        assert RenderDeployer(str(tmp_path), dry_run=True).deploy() is True
    assert "start_command" in caplog.text
    assert fake_http["calls"] == []


def test_render_redeploys_configured_service(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    fake_http["queue"].extend(
        [
            FakeResponse(201, {}),
            FakeResponse(200, {"serviceDetails": {"url": "https://app.onrender.com"}}),
        ]
    )
    deployer = RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"})

    assert deployer.deploy() is True
    assert fake_http["calls"][0]["method"] == "POST"
    assert fake_http["calls"][0]["url"].endswith("/services/srv-9/deploys")
    assert deployer.deployed_url == "https://app.onrender.com"


@pytest.mark.parametrize(
    "remote",
    [
        "https://ghp_TOKEN123@github.com/acme/app.git\n",
        "https://user:ghp_TOKEN123@github.com/acme/app.git\n",
    ],
)
def test_render_never_sends_or_logs_credentials_from_the_origin_url(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog, remote
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli, remote=remote)
    fake_http["queue"].append(
        FakeResponse(201, {"service": {"id": "srv-1", "serviceDetails": {}}})
    )
    deployer = RenderDeployer(str(tmp_path), {"start_command": "gunicorn app:app"})

    with caplog.at_level("INFO"):
        assert deployer.deploy() is True

    assert fake_http["calls"][0]["json"]["repo"] == "https://github.com/acme/app"
    assert "ghp_TOKEN123" not in json.dumps(fake_http["calls"])
    assert "ghp_TOKEN123" not in caplog.text
    assert "contains credentials" in caplog.text


@pytest.mark.parametrize(
    "service_id", ["../owners", "srv-1/deploys?x=", "srv 1", "srv-1#frag"]
)
def test_render_rejects_a_service_id_that_could_change_the_api_path(
    tmp_path, fake_cli, fake_http, monkeypatch, service_id
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)

    deployer = RenderDeployer(str(tmp_path), {"render_service_id": service_id})
    assert deployer.deploy() is False
    assert deployer.rollback_live() is False
    assert fake_http["calls"] == []


@pytest.fixture
def fake_clock(monkeypatch):
    """Replace the deployer's clock so waiting for a deploy costs no real time."""
    clock = {"now": 0.0, "sleeps": []}

    def sleep(seconds):
        clock["sleeps"].append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(
        render_module,
        "time",
        SimpleNamespace(monotonic=lambda: clock["now"], sleep=sleep),
    )
    return clock


def _redeploy_queue(fake_http, *statuses):
    fake_http["queue"].extend(
        [FakeResponse(201, {"id": "dep-1"}), FakeResponse(200, {})]
    )
    fake_http["queue"].extend(
        FakeResponse(200, {"id": "dep-1", "status": s}) for s in statuses
    )


def test_render_redeploy_waits_until_live(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    _redeploy_queue(fake_http, "created", "build_in_progress", "live")

    assert (
        RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"}).deploy() is True
    )
    polls = [
        c
        for c in fake_http["calls"]
        if c["url"].endswith("/services/srv-9/deploys/dep-1")
    ]
    assert len(polls) == 3 and all(c["method"] == "GET" for c in polls)
    assert fake_clock["sleeps"] == [render_module.POLL_INTERVAL] * 2


def test_render_redeploy_fails_when_the_build_fails(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    _redeploy_queue(fake_http, "build_in_progress", "build_failed")

    with caplog.at_level("ERROR"):
        assert (
            RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"}).deploy()
            is False
        )
    assert "build failed" in caplog.text


@pytest.mark.parametrize(
    "status, message",
    [
        ("canceled", "was canceled"),
        ("deactivated", "replaced by a newer one"),
        ("update_failed", "failed to start"),
        ("pre_deploy_failed", "pre-deploy command failed"),
    ],
)
def test_render_redeploy_fails_on_stopped_deploy_without_retrying(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch, caplog, status, message
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    _redeploy_queue(fake_http, "build_in_progress", status)

    with caplog.at_level("ERROR"):
        assert (
            RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"}).deploy()
            is False
        )
    assert message in caplog.text
    assert SECRET not in caplog.text
    assert len([c for c in fake_http["calls"] if c["method"] == "POST"]) == 1


def test_render_redeploy_times_out_without_retrying(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    _redeploy_queue(fake_http, *["build_in_progress"] * 10)
    deployer = RenderDeployer(
        str(tmp_path), {"render_service_id": "srv-9", "render_wait_timeout": 25}
    )

    with caplog.at_level("ERROR"):
        assert deployer.deploy() is False
    assert "after 25 seconds" in caplog.text
    deploy_posts = [c for c in fake_http["calls"] if c["method"] == "POST"]
    assert len(deploy_posts) == 1
    assert sum(fake_clock["sleeps"]) <= 25


def test_render_wait_timeout_zero_does_not_poll(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    _redeploy_queue(fake_http)
    deployer = RenderDeployer(
        str(tmp_path), {"render_service_id": "srv-9", "render_wait_timeout": 0}
    )

    assert deployer.deploy() is True
    assert [c["method"] for c in fake_http["calls"]] == ["POST", "GET"]
    assert fake_clock["sleeps"] == []


@pytest.mark.parametrize("value", ["soon", -5, 1.5, True])
def test_render_rejects_invalid_wait_timeout_before_any_call(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog, value
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)

    with caplog.at_level("ERROR"):
        deployer = RenderDeployer(
            str(tmp_path), {"render_service_id": "srv-9", "render_wait_timeout": value}
        )
        assert deployer.deploy() is False
    assert fake_http["calls"] == []
    assert "render_wait_timeout" in caplog.text


def test_render_wait_reports_unreadable_status_and_hides_key(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    fake_http["queue"].extend(
        [
            FakeResponse(201, {"id": "dep-1"}),
            FakeResponse(200, {}),
            FakeResponse(500, text=f"oops {SECRET}"),
        ]
    )

    with caplog.at_level("ERROR"):
        assert (
            RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"}).deploy()
            is False
        )
    assert "Could not read the status of deploy dep-1" in caplog.text
    assert SECRET not in caplog.text
    assert len([c for c in fake_http["calls"] if c["method"] == "POST"]) == 1


def test_render_interrupted_wait_stops_cleanly(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _render_git_responses(fake_cli)
    _redeploy_queue(fake_http, "build_in_progress")

    def interrupt(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(
        render_module, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=interrupt)
    )
    with caplog.at_level("ERROR"):
        assert (
            RenderDeployer(str(tmp_path), {"render_service_id": "srv-9"}).deploy()
            is False
        )
    assert "continues on Render" in caplog.text


def test_render_create_waits_for_the_first_deploy(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)
    fake_http["queue"].extend(
        [
            FakeResponse(
                201,
                {
                    "service": {
                        "id": "srv-5",
                        "serviceDetails": {"url": "https://a.onrender.com"},
                    },
                    "deployId": "dep-7",
                },
            ),
            FakeResponse(200, {"id": "dep-7", "status": "build_in_progress"}),
            FakeResponse(200, {"id": "dep-7", "status": "live"}),
        ]
    )
    deployer = RenderDeployer(str(tmp_path), {"start_command": "gunicorn app:app"})

    assert deployer.deploy() is True
    assert fake_http["calls"][1]["url"].endswith("/services/srv-5/deploys/dep-7")
    assert deployer.deployed_url == "https://a.onrender.com"


def test_render_create_fails_when_the_first_build_fails(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)
    fake_http["queue"].extend(
        [
            FakeResponse(
                201,
                {"service": {"id": "srv-5", "serviceDetails": {}}, "deployId": "dep-7"},
            ),
            FakeResponse(200, {"id": "dep-7", "status": "build_failed"}),
        ]
    )

    assert (
        RenderDeployer(str(tmp_path), {"start_command": "gunicorn app:app"}).deploy()
        is False
    )


def test_render_dry_run_does_not_wait(
    tmp_path, fake_cli, fake_http, fake_clock, monkeypatch
):
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    deployer = RenderDeployer(
        str(tmp_path), {"render_service_id": "srv-9"}, dry_run=True
    )

    assert deployer.deploy() is True
    assert fake_http["calls"] == []
    assert fake_clock["sleeps"] == []


def test_render_api_error_hides_key(tmp_path, fake_cli, fake_http, monkeypatch, caplog):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    monkeypatch.setenv("RENDER_OWNER_ID", "own-1")
    _render_git_responses(fake_cli)
    fake_http["queue"].append(FakeResponse(401, text=f"bad token {SECRET}"))

    with caplog.at_level("ERROR"):
        assert (
            RenderDeployer(
                str(tmp_path), {"start_command": "gunicorn app:app"}
            ).deploy()
            is False
        )
    assert SECRET not in caplog.text
    assert "HTTP 401" in caplog.text


def test_render_missing_key_never_calls_api(tmp_path, fake_cli, fake_http, monkeypatch):
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    assert RenderDeployer(str(tmp_path)).deploy() is False
    assert fake_http["calls"] == []
    assert fake_cli.calls == []


def test_render_dry_run_does_not_claim_a_deploy_was_triggered(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    deployer = RenderDeployer(
        str(tmp_path), {"render_service_id": "srv-9"}, dry_run=True
    )

    with caplog.at_level("INFO"):
        assert deployer.deploy() is True
    assert "Triggered" not in caplog.text
    assert "would call POST" in caplog.text


def test_render_dry_run_makes_no_requests(tmp_path, fake_cli, fake_http, monkeypatch):
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    monkeypatch.delenv("RENDER_OWNER_ID", raising=False)

    assert RenderDeployer(str(tmp_path), dry_run=True).deploy() is True
    assert fake_http["calls"] == []
    assert fake_cli.calls == []


# --- Render live rollback (REST API) ------------------------------------------


def _deploy(
    deploy_id, status, created, trigger="new_commit", message="change", commit_id="abc"
):
    return {
        "deploy": {
            "id": deploy_id,
            "status": status,
            "createdAt": created,
            "trigger": trigger,
            "commit": {"id": commit_id, "message": message},
        },
        "cursor": deploy_id,
    }


def _rollback_deployer(tmp_path, **kwargs):
    return RenderDeployer(str(tmp_path), {"render_service_id": "srv-1"}, **kwargs)


def test_render_rollback_targets_previous_successful_deploy(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].extend(
        [
            FakeResponse(
                200,
                [
                    _deploy("dpl-3", "live", "2026-01-03T00:00:00Z"),
                    _deploy("dpl-2", "deactivated", "2026-01-02T00:00:00Z"),
                    _deploy("dpl-1", "deactivated", "2026-01-01T00:00:00Z"),
                ],
            ),
            FakeResponse(201, {"id": "dpl-4"}),
            FakeResponse(200, {"autoDeployTrigger": "commit"}),
        ]
    )

    assert _rollback_deployer(tmp_path).rollback_live() is True
    get_call, post_call, state_call = fake_http["calls"]
    assert get_call["method"] == "GET" and "/services/srv-1/deploys" in get_call["url"]
    assert post_call["method"] == "POST" and post_call["url"].endswith(
        "/services/srv-1/rollback"
    )
    assert post_call["json"] == {"deployId": "dpl-2"}
    assert state_call["method"] == "GET" and state_call["url"].endswith(
        "/services/srv-1"
    )
    assert not any(
        c["url"].endswith("/deploys") and c["method"] == "POST"
        for c in fake_http["calls"]
    )
    assert fake_cli.calls == []


def test_render_rollback_warns_when_target_has_same_commit_as_live(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].extend(
        [
            FakeResponse(
                200,
                [
                    _deploy("dpl-2", "live", "2026-01-02T00:00:00Z", commit_id="same"),
                    _deploy(
                        "dpl-1", "deactivated", "2026-01-01T00:00:00Z", commit_id="same"
                    ),
                ],
            ),
            FakeResponse(201, {}),
            FakeResponse(200, {"autoDeployTrigger": "commit"}),
        ]
    )

    with caplog.at_level("WARNING"):
        assert _rollback_deployer(tmp_path).rollback_live() is True
    assert "same commit as the live one" in caplog.text
    assert fake_http["calls"][1]["json"] == {"deployId": "dpl-1"}


def test_render_rollback_does_not_warn_for_a_different_commit(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].extend(
        [
            FakeResponse(
                200,
                [
                    _deploy("dpl-2", "live", "2026-01-02T00:00:00Z", commit_id="new"),
                    _deploy(
                        "dpl-1", "deactivated", "2026-01-01T00:00:00Z", commit_id="old"
                    ),
                ],
            ),
            FakeResponse(201, {}),
            FakeResponse(200, {"autoDeployTrigger": "commit"}),
        ]
    )

    with caplog.at_level("WARNING"):
        assert _rollback_deployer(tmp_path).rollback_live() is True
    assert "same commit as the live one" not in caplog.text


def test_render_rollback_skips_failed_builds(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].extend(
        [
            FakeResponse(
                200,
                [
                    _deploy("dpl-4", "build_failed", "2026-01-04T00:00:00Z"),
                    _deploy("dpl-3", "live", "2026-01-03T00:00:00Z"),
                    _deploy("dpl-2", "update_failed", "2026-01-02T12:00:00Z"),
                    _deploy("dpl-1", "deactivated", "2026-01-01T00:00:00Z"),
                ],
            ),
            FakeResponse(201, {}),
            FakeResponse(200, {"autoDeployTrigger": "commit"}),
        ]
    )

    assert _rollback_deployer(tmp_path).rollback_live() is True
    assert fake_http["calls"][1]["json"] == {"deployId": "dpl-1"}


def test_render_rollback_without_previous_deploy_does_nothing(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].append(
        FakeResponse(200, [_deploy("dpl-1", "live", "2026-01-01T00:00:00Z")])
    )

    with caplog.at_level("ERROR"):
        assert _rollback_deployer(tmp_path).rollback_live() is False
    assert [c["method"] for c in fake_http["calls"]] == ["GET"]
    assert "No earlier successful deploy" in caplog.text


def test_render_rollback_with_no_deploys_at_all(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].append(FakeResponse(200, []))

    assert _rollback_deployer(tmp_path).rollback_live() is False
    assert [c["method"] for c in fake_http["calls"]] == ["GET"]


def test_render_rollback_refuses_to_flip_back_after_a_rollback(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].append(
        FakeResponse(
            200,
            [
                _deploy("dpl-3", "live", "2026-01-03T00:00:00Z", trigger="rollback"),
                _deploy("dpl-2", "deactivated", "2026-01-02T00:00:00Z"),
                _deploy("dpl-1", "deactivated", "2026-01-01T00:00:00Z"),
            ],
        )
    )

    assert _rollback_deployer(tmp_path).rollback_live() is False
    assert [c["method"] for c in fake_http["calls"]] == ["GET"]


def test_render_rollback_needs_service_id(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)

    with caplog.at_level("ERROR"):
        assert RenderDeployer(str(tmp_path)).rollback_live() is False
    assert "render_service_id" in caplog.text
    assert fake_http["calls"] == []


def test_render_rollback_needs_api_key(tmp_path, fake_cli, fake_http, monkeypatch):
    monkeypatch.delenv("RENDER_API_KEY", raising=False)

    assert _rollback_deployer(tmp_path).rollback_live() is False
    assert fake_http["calls"] == []


def test_render_rollback_api_error_is_reported_and_hides_key(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].extend(
        [
            FakeResponse(
                200,
                [
                    _deploy("dpl-2", "live", "2026-01-02T00:00:00Z"),
                    _deploy("dpl-1", "deactivated", "2026-01-01T00:00:00Z"),
                ],
            ),
            FakeResponse(400, text=f"artifact gone {SECRET}"),
        ]
    )

    with caplog.at_level("ERROR"):
        assert _rollback_deployer(tmp_path).rollback_live() is False
    assert "HTTP 400" in caplog.text
    assert SECRET not in caplog.text


def _autodeploy_scenario(tmp_path, fake_http, service_payload):
    fake_http["queue"].extend(
        [
            FakeResponse(
                200,
                [
                    _deploy("dpl-2", "live", "2026-01-02T00:00:00Z"),
                    _deploy("dpl-1", "deactivated", "2026-01-01T00:00:00Z"),
                ],
            ),
            FakeResponse(201, {}),
            FakeResponse(200, service_payload),
        ]
    )
    return _rollback_deployer(tmp_path)


def test_render_rollback_reports_autodeploy_switched_off(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    """A live test showed Render turns autodeploy off on rollback despite its docs."""
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    deployer = _autodeploy_scenario(tmp_path, fake_http, {"autoDeployTrigger": "off"})

    with caplog.at_level("WARNING"):
        assert deployer.rollback_live() is True
    assert "Autodeploy is now OFF" in caplog.text


def test_render_rollback_reports_autodeploy_still_on(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    deployer = _autodeploy_scenario(
        tmp_path, fake_http, {"autoDeployTrigger": "commit"}
    )

    with caplog.at_level("WARNING"):
        assert deployer.rollback_live() is True
    assert "Autodeploy is still on (commit)" in caplog.text


@pytest.mark.parametrize(
    "legacy, expected",
    [("no", "Autodeploy is now OFF"), ("yes", "Autodeploy is still on")],
)
def test_render_rollback_reads_legacy_autodeploy_field(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog, legacy, expected
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    deployer = _autodeploy_scenario(tmp_path, fake_http, {"autoDeploy": legacy})

    with caplog.at_level("WARNING"):
        assert deployer.rollback_live() is True
    assert expected in caplog.text


def test_render_rollback_still_succeeds_when_autodeploy_state_is_unreadable(
    tmp_path, fake_cli, fake_http, monkeypatch, caplog
):
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    deployer = _autodeploy_scenario(tmp_path, fake_http, {})

    with caplog.at_level("WARNING"):
        assert deployer.rollback_live() is True
    assert "Could not read the autodeploy setting" in caplog.text


def test_render_rollback_dry_run_makes_no_requests(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    monkeypatch.delenv("RENDER_API_KEY", raising=False)

    assert _rollback_deployer(tmp_path, dry_run=True).rollback_live() is True
    assert fake_http["calls"] == []


def test_render_rollback_method_never_redeploys_current_code(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    """The old behavior called deploy(), which could create a new service."""
    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    fake_http["queue"].append(FakeResponse(200, []))

    assert _rollback_deployer(tmp_path).rollback({"platform": "render"}) is False
    assert [c["method"] for c in fake_http["calls"]] == ["GET"]
    assert fake_cli.calls == []


def test_platforms_without_live_rollback_say_so(tmp_path, fake_cli, caplog):
    with caplog.at_level("ERROR"):
        assert RailwayDeployer(str(tmp_path)).rollback_live() is False
        assert HerokuDeployer(str(tmp_path)).rollback_live() is False
    assert "not supported" in caplog.text
    assert RailwayDeployer.supports_live_rollback is False
    assert HerokuDeployer.supports_live_rollback is False
    assert RenderDeployer.supports_live_rollback is True
    assert VercelDeployer.supports_live_rollback is True
    assert fake_cli.calls == []


VERCEL_LIST = "vercel list --environment production --status READY --json"
VERCEL_ROLLBACK_V1 = "vercel rollback https://app-v1.vercel.app --yes --timeout 3m"


def _vercel_list_output(*deployments):
    items = [
        {"url": url, "state": "READY", "target": "production", "createdAt": created}
        for url, created in deployments
    ]
    return _cp(stdout=json.dumps({"deployments": items, "pagination": {}}))


def test_vercel_rollback_live_targets_the_second_newest_ready_deployment(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    # Listed out of order on purpose: the tool must sort by creation time.
    fake_cli.responses[VERCEL_LIST] = _vercel_list_output(
        ("app-v1.vercel.app", 100),
        ("app-v3.vercel.app", 300),
        ("app-v2.vercel.app", 200),
    )
    fake_cli.responses[
        "vercel rollback https://app-v2.vercel.app --yes --timeout 3m"
    ] = _cp(stdout="Success! Rolled back\n")

    with caplog.at_level("INFO"):
        assert VercelDeployer(str(tmp_path)).rollback_live() is True
    assert fake_cli.commands == [
        VERCEL_LIST,
        "vercel rollback https://app-v2.vercel.app --yes --timeout 3m",
    ]
    assert all(c["env"]["VERCEL_TOKEN"] == SECRET for c in fake_cli.calls)
    assert all(SECRET not in command for command in fake_cli.commands)
    assert "vercel promote" in caplog.text


def test_vercel_rollback_live_needs_two_ready_deployments(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    fake_cli.responses[VERCEL_LIST] = _vercel_list_output(("app-v1.vercel.app", 100))

    with caplog.at_level("ERROR"):
        assert VercelDeployer(str(tmp_path)).rollback_live() is False
    assert "at least two successful production deployments" in caplog.text
    assert fake_cli.commands == [VERCEL_LIST]


def test_vercel_rollback_live_unreadable_list_changes_nothing(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    fake_cli.responses[VERCEL_LIST] = _cp(stdout="not json")

    with caplog.at_level("ERROR"):
        assert VercelDeployer(str(tmp_path)).rollback_live() is False
    assert "Could not read the list of Vercel deployments" in caplog.text
    assert fake_cli.commands == [VERCEL_LIST]


def test_vercel_rollback_live_failure_returns_false_and_hides_token(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    fake_cli.responses[VERCEL_LIST] = _vercel_list_output(
        ("app-v2.vercel.app", 200), ("app-v1.vercel.app", 100)
    )
    fake_cli.responses[VERCEL_ROLLBACK_V1] = _cp(
        stderr=f"To rollback further than the previous production deployment, "
        f"upgrade to pro. {SECRET}",
        returncode=1,
    )

    with caplog.at_level("ERROR"):
        assert VercelDeployer(str(tmp_path)).rollback_live() is False
    assert "upgrade to pro" in caplog.text
    assert SECRET not in caplog.text
    assert fake_cli.commands.count(VERCEL_ROLLBACK_V1) == 1


def test_vercel_rollback_live_list_failure_hides_token_and_stops(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    fake_cli.responses[VERCEL_LIST] = _cp(
        stderr=f"Error: User not found. {SECRET}", returncode=1
    )

    with caplog.at_level("ERROR"):
        assert VercelDeployer(str(tmp_path)).rollback_live() is False
    assert "User not found" in caplog.text
    assert SECRET not in caplog.text
    assert fake_cli.commands == [VERCEL_LIST]


def test_vercel_rollback_live_needs_token_and_runs_nothing(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)

    with caplog.at_level("ERROR"):
        assert VercelDeployer(str(tmp_path)).rollback_live() is False
    assert "VERCEL_TOKEN is not set" in caplog.text
    assert fake_cli.calls == []


def test_vercel_rollback_live_dry_run_executes_nothing(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.delenv("VERCEL_TOKEN", raising=False)

    with caplog.at_level("INFO"):
        assert VercelDeployer(str(tmp_path), dry_run=True).rollback_live() is True
    assert fake_cli.calls == []
    assert f"would run: {VERCEL_LIST}" in caplog.text
    assert "would run: vercel rollback <previous production deployment>" in caplog.text
    assert "vercel promote" not in caplog.text


def test_vercel_rollback_live_missing_cli_fails_cleanly(
    tmp_path, fake_cli, monkeypatch, caplog
):
    monkeypatch.setenv("VERCEL_TOKEN", SECRET)
    monkeypatch.setattr(shutil, "which", lambda name: None)

    with caplog.at_level("ERROR"):
        assert VercelDeployer(str(tmp_path)).rollback_live() is False
    assert "'vercel' was not found on PATH" in caplog.text


def _write_project(tmp_path, with_record=True):
    (tmp_path / "deployment.yaml").write_text(
        "platform: render\nstart_command: gunicorn app:app\nrender_service_id: srv-1\n",
        encoding="utf-8",
    )
    if with_record:
        record = tmp_path / ".deployment"
        record.mkdir()
        (record / "render_1.json").write_text(
            '{"id": "render_1", "platform": "render", "timestamp": "2026-01-01T00:00:00+00:00"}',
            encoding="utf-8",
        )


def test_deployer_rollback_live_uses_platform_from_latest_record(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    from multi_platform_deployer import Deployer

    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _write_project(tmp_path)
    fake_http["queue"].extend(
        [
            FakeResponse(
                200,
                [
                    _deploy("dpl-2", "live", "2026-01-02T00:00:00Z"),
                    _deploy("dpl-1", "deactivated", "2026-01-01T00:00:00Z"),
                ],
            ),
            FakeResponse(201, {}),
            FakeResponse(200, {"autoDeployTrigger": "commit"}),
        ]
    )

    assert Deployer(str(tmp_path)).rollback_live() is True
    assert fake_http["calls"][1]["json"] == {"deployId": "dpl-1"}


def test_deployer_rollback_live_without_records_fails_cleanly(
    tmp_path, fake_cli, fake_http, monkeypatch
):
    from multi_platform_deployer import Deployer

    monkeypatch.setenv("RENDER_API_KEY", SECRET)
    _write_project(tmp_path, with_record=False)

    assert Deployer(str(tmp_path)).rollback_live() is False
    assert fake_http["calls"] == []
