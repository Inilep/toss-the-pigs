import pytest
from conftest import Answer, dial, recorded

from dashboard.client import ServiceError
from dashboard.services import arr

RADARR_QUEUE, SONARR_QUEUE = arr.Radarr.queue, arr.Sonarr.queue


def item(facts, title):
    return next(item for item in facts.items if title in (item.title, item.release))


def test_a_download_with_its_proper_name(connected):
    metropolis = item(connected("radarr")[1].fetch(), "Metropolis")
    assert (metropolis.year, metropolis.tmdb, metropolis.page) == (1927, 19, "/movie/19")
    assert metropolis.hash == "c2ce4f2959e1224a461761c0bec05f3cc003486a"  # the way qBittorrent writes it
    assert metropolis.state == "downloading"


def test_a_season_pack_is_one_download(connected):
    facts = connected("sonarr")[1].fetch()
    assert len(facts.items) == 4
    pack = item(facts, "The Adventures of Robin Hood")
    assert pack.seasons == {2: [1, 2, 3, 4, 5, 6, 7, 8]}
    assert pack.page == "/series/the-adventures-of-robin-hood"


def test_every_state_radarr_can_be_in(connected):
    facts = connected("radarr", "every state")[1].fetch()
    states = {}
    for each in facts.items:
        states.setdefault(each.state, []).append(each.title or each.release)
    assert sorted(states) == ["downloading", "held", "stuck"]
    assert states["held"] == ["The Lost World", "The Golem"]
    assert states["downloading"] == [  # qBittorrent knows better what is wrong with some of these
        "Missing.Files.Film.1934.1080p.BluRay.x264-LAB",
        "The Phantom of the Opera",
        "Dementia 13",
        "The Cabinet of Dr. Caligari",
        "White Zombie",
        "Carnival of Souls",
        "The Little Shop of Horrors",
    ]
    assert len(states["stuck"]) == 12 and "The Lost World" in states["stuck"]


@pytest.mark.parametrize("title, why", [
    ("D.O.A.", "Not an upgrade for existing movie file. Existing quality: Bluray-1080p. New Quality DVD"),
    ("Safety Last!", "Failed to import movie, Root folder missing"),
    ("Reefer Madness", "File is suspected multi-part file, Radarr doesn't support this. Sample"),
    ("Gulliver's Travels", "Caution: Found executable file"),
])
def test_why_an_import_is_stuck(connected, title, why):
    assert item(connected("radarr", "every state")[1].fetch(), title).why == why


def test_an_episode_that_has_no_title_yet():
    """Sonarr waits up to two days for one, and then imports it by itself."""
    heading = {"title": "One or more episodes expected in this release were not imported", "messages": []}
    untitled = {"title": "Show.S01E05-LAB.mkv", "messages": ["Episode has a TBA title and recently aired"]}
    worse = {"title": "Show.S01E06-LAB.mkv", "messages": ["Not an upgrade for existing episode file(s)"]}
    record = {"status": "completed", "trackedDownloadStatus": "warning"}
    assert arr.state(record | {"statusMessages": [heading, untitled]}) == "held"
    assert arr.state(record | {"statusMessages": [heading, untitled, worse]}) == "stuck"
    assert arr.state(record | {"statusMessages": [heading]}) == "stuck"


def test_a_reason_without_messages():
    heading = {"title": "One or more episodes expected in this release were not imported", "messages": []}
    assert arr.reason({"statusMessages": [heading]}) == heading["title"]
    assert arr.reason({"errorMessage": "Path matches client base download directory."}) == (
        "Path matches client base download directory"
    )
    assert arr.reason({}) is None


def test_stuck_shows(connected):
    facts = connected("sonarr", "stuck imports")[1].fetch()
    stuck = [each for each in facts.items if each.state == "stuck"]
    assert stuck and all(each.why for each in stuck)


def test_names_survive_a_restart_of_either_side(connected):
    server, radarr = connected("radarr")
    before = {each.hash: each.title for each in radarr.fetch().items}
    server.answers[RADARR_QUEUE] = []
    after = radarr.fetch().items
    assert {each.hash: each.title for each in after} == before
    assert {each.state for each in after} == {"gone"}


def test_the_library_is_read_again_once_a_download_is_done(connected):
    server, radarr = connected("radarr")
    radarr.fetch(), radarr.fetch()
    assert server.paths().count("/api/v3/movie") == 1
    server.answers[RADARR_QUEUE] = server.answers[RADARR_QUEUE][1:]
    radarr.fetch()
    assert server.paths().count("/api/v3/movie") == 1  # but not more than once a minute
    radarr._library_asked -= 61
    radarr.fetch()
    radarr._library_asked -= 61
    radarr.fetch()
    assert server.paths().count("/api/v3/movie") == 2


def test_the_library(connected):
    movies = connected("radarr")[1].fetch().library
    assert movies["tmdb", 10331].have and not movies["tmdb", 20367].have
    shows = connected("sonarr")[1].fetch().library
    assert shows["tvdb", 170551].seasons == {1: arr.Season(monitored=True, wanted=6, have=4, total=6)}
    assert shows["tmdb", 32968] is shows["tvdb", 170551]


def test_what_somebody_took_out_of_the_library(connected, later):
    server, radarr = connected("radarr")
    assert radarr.fetch().removed == {}
    server.answers["/api/v3/movie"] = server.answers["/api/v3/movie"][1:]
    later(901)
    assert list(radarr.fetch().removed) == [("tmdb", 19)]


def test_complaints_are_grouped_and_advice_left_out(connected):
    facts = connected("radarr", "many complaints")[1].fetch()
    assert {(trouble.kind, trouble.level) for trouble in facts.troubles} == {
        ("client", "error"),
        ("folder", "error"),
        ("mount", "error"),
        ("indexers", "warning"),
    }
    client = next(trouble for trouble in facts.troubles if trouble.kind == "client")
    assert " " in client.message  # this version of Radarr sends the bare name of the message


def test_a_library_folder_that_is_back(connected):
    """Radarr's health page can be hours behind."""
    folders = [{"path": path, "accessible": True, "freeSpace": 5, "id": 1} for path in ("/movies", "/movies/lib2", "/gone/")]
    radarr = connected("radarr", "many complaints", answers={"/api/v3/rootfolder": folders})[1]
    assert "folder" not in {trouble.kind for trouble in radarr.fetch().troubles}


def test_movies_in_a_folder_that_is_not_listed_any_more(connected):
    """Radarr knows that their folder has gone, although it isn't one of the library folders."""
    folders = recorded("radarr")["/api/v3/rootfolder"]
    radarr = connected("radarr", "many complaints", answers={"/api/v3/rootfolder": folders})[1]
    assert missing(radarr.fetch()) == ["Multiple root folders are missing: /gone | /movies/lib2"]


def test_how_long_a_complaint_has_lasted(connected):
    server, sonarr = connected("sonarr", "indexers down")
    [first] = sonarr.fetch().troubles
    [again] = sonarr.fetch().troubles
    assert (first.kind, first.level) == ("indexers", "error") and again.since == first.since
    server.answers["/api/v3/health"] = []
    assert sonarr.fetch().troubles == []


def test_updates_are_not_complaints(connected):
    facts = connected("sonarr", "update")[1].fetch()
    assert facts.outdated and not facts.troubles


def test_disks(connected):
    """Each folder is matched to the disk it is really on, even if Sonarr leaves that one off its list."""
    [tv] = connected("sonarr")[1].fetch().disks
    assert (tv.folder, tv.total) == ("/tv", 270553174016)
    disks = {disk.folder: disk for disk in connected("sonarr", "several disks")[1].fetch().disks}
    assert disks["/media2"].free == 314572800 and disks["/media2"].total is None
    assert disks["/tvro"].total == 270553174016
    assert "/nothere" not in disks


@pytest.mark.parametrize("mount, path, inside", [
    ("/", "/movies", True), ("/movies", "/movies", True), ("/movies", "/movies/", True), ("/movies", "/movies2", False),
    ("D:\\", "D:\\Movies", True), ("C:\\", "D:\\Movies", False), ("\\\\nas\\media", "\\\\nas\\media\\tv", True),
])  # fmt: skip
def test_which_disk_a_folder_is_on(mount, path, inside):
    assert arr.holds(mount, path) is inside


# ------------------------------------------------------------------ disks that go missing

GB = 10**9
FILMS = {"path": "/mnt/films", "freeSpace": 90 * GB, "totalSpace": 4000 * GB}
SYSTEM = {"path": "/", "freeSpace": 40 * GB, "totalSpace": 250 * GB}
DISKS, FOLDERS, MOVIES = "/api/v3/diskspace", "/api/v3/rootfolder", "/api/v3/movie"
TITLES = ["Metropolis (1927)", "Nosferatu (1922)", "Charade (1963)", "Detour (1945)"]


def folder(path, free=FILMS["freeSpace"]):
    """Radarr leaves the free space out when it can't find the folder."""
    return {"path": path, "accessible": free is not None, "id": 1} | ({} if free is None else {"freeSpace": free})


def inside(path, titles):
    return {f"/api/v3/filesystem?path={path}/": {"directories": [{"name": title} for title in titles], "files": []}}


def library(path, titles=TITLES, files=True, inside=inside):
    """A library folder on a disk of its own, with some movies in it."""
    movie = recorded("radarr")[MOVIES][0] | {"hasFile": files}
    movies = [movie | {"tmdbId": id, "path": f"{path}/{title}"} for id, title in enumerate(titles)]
    return {DISKS: [SYSTEM, FILMS], FOLDERS: [folder(path)], MOVIES: movies} | inside(path, titles if files else [])


def left_behind(path):
    """What Radarr says once that disk has gone. If it was mounted on the library folder itself, that still
    looks fine, but it's empty and on the system disk."""
    mount_point = path == FILMS["path"]
    return {DISKS: [SYSTEM], FOLDERS: [folder(path, SYSTEM["freeSpace"] if mount_point else None)]} | inside(path, [])


def missing(facts):
    return [trouble.message for trouble in facts.troubles if trouble.kind == "folder" and trouble.level == "error"]


@pytest.mark.parametrize("path", ["/mnt/films/Movies", "/mnt/films"])
def test_a_disk_that_has_gone(connected, later, path):
    """Radarr itself takes hours to notice, or never does."""
    server, radarr = connected("radarr", answers=library(path))
    assert radarr.fetch().disks == [arr.Disk(path, 90 * GB, 4000 * GB)]
    server.answers |= left_behind(path)
    later(60)
    facts = radarr.fetch()
    assert facts.disks == [] and not missing(facts)  # it may only be slow, so look twice
    later(60)
    assert missing(radarr.fetch()) == [f"Missing or empty: {path}"]
    asked = server.paths().count(FOLDERS)
    later(240)
    assert missing(radarr.fetch()) and server.paths().count(FOLDERS) == asked  # let the other disks sleep
    server.answers |= library(path)
    later(60)
    for _ in range(3):
        facts = radarr.fetch()
        assert facts.disks == [arr.Disk(path, 90 * GB, 4000 * GB)] and not missing(facts)
        later(300)


def test_a_disk_that_did_not_come_up(connected, later):
    """After a power cut, say. Then there's no way to know that there ever was another disk."""
    server, radarr = connected("radarr", answers=library("/mnt/films") | left_behind("/mnt/films"))
    assert not missing(radarr.fetch())
    later(60)
    assert missing(radarr.fetch())


def test_a_container_that_started_without_the_disk(connected, later):
    """Docker makes an empty folder in its place, and Radarr goes on listing that as a disk."""
    server, radarr = connected("radarr", answers=library("/mnt/films"))
    radarr.fetch()
    server.answers |= left_behind("/mnt/films") | {DISKS: [SYSTEM, SYSTEM | {"path": "/mnt/films"}]}
    later(60)
    assert not radarr.fetch().disks  # rather than how full the system disk is
    later(60)
    assert missing(radarr.fetch())


def test_what_should_be_in_a_folder_becomes_known_later(connected, later):
    """After a restart, Radarr can take a while to list a big library."""
    answers = library("/mnt/films") | left_behind("/mnt/films")
    server, radarr = connected("radarr", answers=answers | {MOVIES: Answer(status=500)})
    radarr.fetch()
    server.answers |= answers
    for _ in range(3):
        later(1000)
        facts = radarr.fetch()
    assert missing(facts)


def test_new_downloads_do_not_hide_a_lost_disk(connected, later):
    """They go into the folder that was left behind, and fill up the system disk."""
    server, radarr = connected("radarr", answers=library("/mnt/films"))
    radarr.fetch()
    server.answers |= left_behind("/mnt/films")
    for _ in range(3):
        later(60)
        facts = radarr.fetch()
    assert missing(facts)
    server.answers |= inside("/mnt/films", TITLES[:1])
    later(300)
    assert missing(radarr.fetch())
    server.answers |= inside("/mnt/films", TITLES[:2])
    later(300)
    assert not missing(radarr.fetch())


def test_an_empty_folder_is_fine_for_a_new_library(connected, later):
    server, radarr = connected("radarr", answers=library("/mnt/films", files=False))
    for _ in range(3):
        assert not missing(radarr.fetch())
        later(3600)


def test_a_library_that_moved_to_the_disk_below(connected, later):
    """The owner copied it over, and then took the old disk out."""
    server, radarr = connected("radarr", answers=library("/mnt/films"))
    radarr.fetch()
    server.answers |= left_behind("/mnt/films") | inside("/mnt/films", TITLES)
    for _ in range(5):
        later(60)
        facts = radarr.fetch()
        assert facts.disks == [arr.Disk("/mnt/films", 40 * GB, 250 * GB)] and not missing(facts)


def test_a_folder_that_was_deleted(connected, later):
    """The disk is still there, so it's Radarr that notices, within hours."""
    server, radarr = connected("radarr", answers=library("/mnt/films/Movies"))
    assert radarr.fetch().disks
    message = "Missing root folder: /mnt/films/Movies"
    server.answers[FOLDERS] = [folder("/mnt/films/Movies", None)]
    server.answers["/api/v3/health"] = [{"source": "RootFolderCheck", "type": "error", "message": message}]
    later(3 * 3600)
    facts = radarr.fetch()
    assert missing(facts) == [message] and not facts.disks


def test_a_library_that_just_moved_to_another_folder(connected, later):
    """The dashboard may not know that yet."""
    server, radarr = connected("radarr", answers=library("/mnt/films/old"))
    radarr.fetch()
    later(arr.FOLDERS_EVERY - 100)
    radarr.fetch()
    server.answers |= library("/mnt/films/new") | inside("/mnt/films/old", [])
    server.answers[FOLDERS] = [folder("/mnt/films/old"), folder("/mnt/films/new")]
    for pause in (100, 60, 60, 300):
        later(pause)
        assert not missing(radarr.fetch())


def test_a_disk_that_takes_long_to_wake_up(connected, later):
    """Radarr calls a folder gone when it has waited for five seconds, but for the list of disks it takes its time."""
    normal = library("/mnt/films")
    server, radarr = connected("radarr", answers=normal | {FOLDERS: [folder("/mnt/films", None)]})
    assert not missing(radarr.fetch())
    assert server.paths().index(DISKS) < server.paths().index(FOLDERS)
    server.answers |= normal
    later(60)
    facts = radarr.fetch()
    assert facts.disks and not missing(facts)


def test_a_network_share(connected, later):
    """Sonarr leaves most of them off the list of disks, and so does Radarr with some."""
    normal = library("/nas/films") | {DISKS: [SYSTEM]}
    server, radarr = connected("radarr", answers=normal)
    assert radarr.fetch().disks == [arr.Disk("/nas/films", 90 * GB, None)]
    server.answers[FOLDERS] = [folder("/nas/films", 0)]
    later(300)
    assert radarr.fetch().disks == [arr.Disk("/nas/films", 0, None)]
    server.answers[FOLDERS] = [folder("/nas/films", None)]
    for pause in (300, 60):
        later(pause)
        facts = radarr.fetch()
    assert missing(facts) and not facts.disks


def test_a_share_with_as_much_space_left_as_the_system_disk(connected, later):
    """That happens on its way to being full."""
    server, radarr = connected("radarr", answers=library("/nas/films") | {DISKS: [SYSTEM]})
    for free in (50, 40, 0):
        server.answers[FOLDERS] = [folder("/nas/films", free * GB)]
        later(300)
        assert radarr.fetch().disks == [arr.Disk("/nas/films", free * GB, None)]


def test_a_share_that_hangs(connected, later):
    """Then Radarr never says how full the disks are, so go easy on it."""
    server, radarr = connected("radarr", answers=library("/mnt/films"))
    radarr.fetch()
    server.answers |= {DISKS: Answer(status=500), FOLDERS: [folder("/mnt/films", None)]}
    for _ in range(2):
        later(300)
        facts = radarr.fetch()
    assert missing(facts) and not facts.disks
    asked = len([path for path in server.paths() if path in (DISKS, FOLDERS)])
    for _ in range(9):
        later(30)
        radarr.fetch()
    assert len([path for path in server.paths() if path in (DISKS, FOLDERS)]) == asked
    server.answers |= library("/mnt/films")
    later(300)
    facts = radarr.fetch()
    assert facts.disks == [arr.Disk("/mnt/films", 90 * GB, 4000 * GB)] and not missing(facts)


def test_a_disk_that_only_left_the_list(connected, later):
    server, radarr = connected("radarr", answers=library("/mnt/films"))
    radarr.fetch()
    server.answers[DISKS] = [SYSTEM]
    for _ in range(4):
        later(300)
        assert not missing(radarr.fetch())
    assert radarr.fetch().disks == [arr.Disk("/mnt/films", 90 * GB, None)]


def test_a_disk_with_another_name(connected, later):
    server, radarr = connected("radarr", answers=library("/mnt/films/Movies"))
    before = radarr.fetch().disks
    server.answers[DISKS] = [SYSTEM, FILMS | {"path": "/mnt/films/Movies"}]
    later(300)
    facts = radarr.fetch()
    assert facts.disks == before and not facts.troubles


def test_much_data_moving_while_the_folders_are_read(connected, later):
    """The free space tells which disk a folder is on, so both have to be asked at the same moment."""
    server, radarr = connected("radarr", answers=library("/mnt/films"))
    radarr.fetch()
    later(arr.FOLDERS_EVERY - 30)
    radarr.fetch()
    server.answers |= {DISKS: [SYSTEM, FILMS | {"freeSpace": 5 * GB}], FOLDERS: [folder("/mnt/films", 5 * GB)]}
    later(30)
    assert radarr.fetch().disks == [arr.Disk("/mnt/films", 5 * GB, 4000 * GB)]


def test_nobody_misses_an_empty_folder(connected, later):
    normal = library("/mnt/films")
    server, radarr = connected("radarr", answers=normal | {FOLDERS: [*normal[FOLDERS], folder("/mnt/old", None)]})
    for _ in range(5):
        assert not missing(radarr.fetch())
        later(600)
    assert server.paths().count(FOLDERS) == 1


@pytest.mark.parametrize("lost", [[DISKS], [FOLDERS], [DISKS, FOLDERS]])
def test_a_bad_moment_is_soon_forgotten(connected, later, lost):
    broken = {path: Answer(status=500) for path in lost}
    server, radarr = connected("radarr", answers=library("/mnt/films") | broken)
    assert all(disk.total is None for disk in radarr.fetch().disks)
    server.answers |= library("/mnt/films")
    later(300)
    [disk] = radarr.fetch().disks
    assert disk.total == 4000 * GB
    server.answers |= broken
    later(300)
    assert radarr.fetch().disks == [disk]  # old news is better than none


def test_a_bad_moment_while_much_data_moves(connected, later):
    """Then the list of disks is too old to tell which one a folder is on."""
    server, radarr = connected("radarr", answers=library("/mnt/films"))
    radarr.fetch()
    server.answers |= {DISKS: Answer(status=500), FOLDERS: [folder("/mnt/films", 10 * GB)]}
    later(300)
    assert radarr.fetch().disks == [arr.Disk("/mnt/films", 10 * GB, None)]
    server.answers[DISKS] = [SYSTEM, FILMS | {"freeSpace": 10 * GB}]
    later(300)
    assert radarr.fetch().disks == [arr.Disk("/mnt/films", 10 * GB, 4000 * GB)]


def test_the_disk_with_its_own_files(connected):
    answers = library("/mnt/films") | {"/api/v3/system/status": {"appData": "/var/lib/radarr", "version": "7.1.2"}}
    own = connected("radarr", answers=answers)[1].fetch().own
    assert own == arr.Disk("/var/lib/radarr", SYSTEM["freeSpace"], SYSTEM["totalSpace"])


def test_a_hanging_extra_does_not_take_the_rest_down(connected):
    broken = {path: Answer(status=500) for path in ("/api/v3/diskspace", "/api/v3/rootfolder", "/api/v3/movie")}
    facts = connected("radarr", answers=broken)[1].fetch()
    assert len(facts.items) == 3 and facts.disks == [] and facts.library is None


LOGIN = "<html><head><title>Login - {}</title></head></html>"


@pytest.mark.parametrize("answers, key, title, words", [
    ({"/login": Answer(LOGIN.format("Radarr"))}, "wrong", "refused the API key", "RADARR_API_KEY"),
    ({"/login": Answer(LOGIN.format("Radarr"))}, "", "needs an API key", "Add RADARR_API_KEY"),
    ({"/login": Answer(LOGIN.format("Sonarr"))}, "right", "isn't at that address", "Sonarr answered"),
])
def test_a_refused_key(serve, answers, key, title, words):
    with pytest.raises(ServiceError) as caught:
        dial(serve(answers, otherwise=Answer(status=401)), "radarr", key=key).fetch()
    assert caught.value.title == title and words in caught.value.detail


@pytest.mark.parametrize("answer, title, words", [
    (Answer(status=307, headers={"Location": "/radarr/api/v3/queue"}), "isn't at that address", "pointed to /radarr"),
    (Answer("<h1>Bad Request - Invalid Hostname</h1>", 400), "doesn't accept that address", "Allowed Hosts"),
    (Answer("<!doctype html><title>Radarr</title>"), "isn't at that address", "RADARR_URL"),
])
def test_a_wrong_address(serve, answer, title, words):
    with pytest.raises(ServiceError) as caught:
        dial(serve(otherwise=answer), "radarr", key="right").fetch()
    assert caught.value.title == title and words in caught.value.detail


def test_only_ever_reads(connected):
    for name in ("radarr", "sonarr"):
        server, service = connected(name)
        service.fetch()
        assert {asked.method for asked in server.asked} == {"GET"}
        assert {asked.headers["X-Api-Key"] for asked in server.asked} == {"PRIVATE-KEY"}
        assert not any("PRIVATE-KEY" in asked.path for asked in server.asked)
