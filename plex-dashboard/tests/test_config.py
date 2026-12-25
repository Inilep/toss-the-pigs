import pytest

from dashboard import __main__, config
from dashboard.config import SettingsError

PASSWORD = "correct horse"


def load(env):
    return config.load({"DASHBOARD_PASSWORD": PASSWORD, **env})


@pytest.mark.parametrize("pasted, expected", [
    ("http://192.168.1.10:7878", "http://192.168.1.10:7878"),
    ("192.168.1.10:7878", "http://192.168.1.10:7878"),
    (" http://nas:7878/ ", "http://nas:7878"),
    ("https://media.example.com/radarr/", "https://media.example.com/radarr"),
    ("http://nas:7878/radarr?x=1#top", "http://nas:7878/radarr"),
])
def test_addresses_are_tidied(pasted, expected):
    assert load({"RADARR_URL": pasted}).services["radarr"].url == expected


@pytest.mark.parametrize("service, pasted, expected", [
    ("plex", "http://nas:32400/web/index.html#!/settings/web/general", "http://nas:32400"),
    ("plex", "http://nas:32400/web", "http://nas:32400"),
    ("jackett", "http://nas:9117/UI/Dashboard#search=x", "http://nas:9117"),
    ("jackett", "https://media.example.com/jackett/UI/Dashboard", "https://media.example.com/jackett"),
    ("radarr", "http://nas:7878/settings/general", "http://nas:7878"),
    ("sonarr", "http://nas:8989/sonarr/activity/queue", "http://nas:8989/sonarr"),
    ("ombi", "http://nas:3579/Settings/Ombi", "http://nas:3579"),
    ("ombi", "https://media.example.com/requests/discover", "https://media.example.com/requests"),
])
def test_addresses_can_be_copied_from_any_page(service, pasted, expected):
    """People do that right after copying the API key from the settings page."""
    assert load({f"{service.upper()}_URL": pasted}).services[service].url == expected


@pytest.mark.parametrize("env, name", [
    ({"RADARR_URL": "http://"}, "RADARR_URL"), ({"SONARR_URL": "ftp://nas"}, "SONARR_URL"),
    ({"OMBI_URL": "http://nas:port"}, "OMBI_URL"), ({"OMBI_LINK": "my server", "OMBI_URL": "nas"}, "OMBI_LINK"),
    ({"DASHBOARD_PORT": "abc"}, "DASHBOARD_PORT"),
])
def test_unusable_settings_name_the_setting(env, name):
    with pytest.raises(SettingsError, match=name):
        load(env)


def test_only_services_with_an_address_are_used():
    settings = load({"PLEX_URL": "nas:32400", "PLEX_TOKEN": "abc", "RADARR_API_KEY": "unused", "SONARR_URL": "  "})
    assert list(settings.services) == ["plex"]
    assert settings.services["plex"].key == "abc"


def test_link_can_differ_from_url():
    settings = load({"RADARR_URL": "http://radarr:7878", "RADARR_LINK": "https://radarr.example.com/", "SONARR_URL": "http://sonarr:8989"})
    assert settings.services["radarr"].link == "https://radarr.example.com"
    assert settings.services["sonarr"].link == "http://sonarr:8989"


def test_a_login_in_the_address_stays_out_of_the_link():
    [radarr] = load({"RADARR_URL": "https://owner:s3cret@media.example.com/radarr"}).services.values()
    assert radarr.url == "https://owner:s3cret@media.example.com/radarr"
    assert radarr.link == "https://media.example.com/radarr"


@pytest.mark.parametrize("login", ["owner:s3c#ret", "owner:s3c/ret", "owner:s3c?ret", "owner:s3c ret", "owner:123/s3cret", "own@er:s3c#ret"])
def test_a_password_that_breaks_the_address(login):
    with pytest.raises(SettingsError, match="RADARR_URL.*%23") as caught:
        load({"RADARR_URL": f"http://{login}@nas:7878"})
    assert "s3c" not in str(caught.value)


def test_a_login_stays_out_of_the_log():
    with pytest.raises(SettingsError, match="RADARR_URL") as caught:
        load({"RADARR_URL": "http://owner:s3cret@nas:78x8"})
    assert "s3cret" not in str(caught.value)


def test_secrets_stay_out_of_logs():
    settings = load({"PLEX_URL": "nas", "PLEX_TOKEN": "s3cret", "QBITTORRENT_URL": "nas", "QBITTORRENT_PASSWORD": "s3cret"})
    assert "s3cret" not in repr(settings) and PASSWORD not in repr(settings)


def test_verify_tls():
    assert load({}).verify_tls is True
    assert load({"VERIFY_TLS": "No"}).verify_tls is False


@pytest.mark.parametrize("password", ["", "   ", "too short"])
def test_a_proper_password_is_required(password):
    with pytest.raises(SettingsError, match="DASHBOARD_PASSWORD") as first:
        load({"DASHBOARD_PASSWORD": password})
    with pytest.raises(SettingsError) as second:
        load({"DASHBOARD_PASSWORD": password})
    suggestion = str(first.value).rpartition(": ")[2]
    assert load({"DASHBOARD_PASSWORD": suggestion}).password == suggestion
    assert str(first.value) != str(second.value), "everyone should be offered a different password"


@pytest.mark.parametrize("saved, in_docker, hint", [(False, False, True), (True, False, False), (False, True, False)])
def test_a_file_with_the_wrong_name(tmp_path, monkeypatch, saved, in_docker, hint):
    """Notepad likes to call it .env.txt."""
    monkeypatch.setattr(__main__, "__file__", str(tmp_path / "dashboard" / "__main__.py"))
    monkeypatch.setattr(__main__, "IN_DOCKER", in_docker)
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    if saved:
        (tmp_path / ".env").touch()
    with pytest.raises(SystemExit) as caught:
        __main__.main()
    assert "DASHBOARD_PASSWORD" in str(caught.value) and (".env.txt" in str(caught.value)) is hint
