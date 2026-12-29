"""H176 — machines from ``~/.ssh/config`` are offered in the gateway form; nothing in it is run."""
from __future__ import annotations

from tests.test_h175_gateways import GW, add, controls, home, hub  # noqa: F401 - fixtures


def test_the_form_offers_the_machines_of_the_ssh_settings(hub, tmp_path, monkeypatch):  # noqa: F811
    folder = tmp_path / "user" / ".ssh"
    (folder / "more").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(folder.parent))
    monkeypatch.setenv("USERPROFILE", str(folder.parent))
    ran = tmp_path / "ran"
    assert hub.get(f"{GW}/ssh-hosts").json() == {"hosts": []}
    (folder / "config").write_text(f"""
# my machines
Include more/*.conf
Host lab lab-*
    HostName lab.example
    Port=2222
Host inner
    ProxyJump lab
Host *.example !plain
    User nobody
Match exec "touch {ran}"
    User matched
Host bare "quoted name"
Host *
    User nerva
    IdentityFile ~/.ssh/id_ed25519
    IdentityFile ~/.ssh/other
""", encoding="utf-8")
    (folder / "more" / "a.conf").write_text("Host disk\n  HostName %h.example # note\n  User keeper\n"
                                            "Include a.conf\nInclude more/a.conf\n", encoding="utf-8")
    rows = {row["name"]: row for row in hub.get(f"{GW}/ssh-hosts").json()["hosts"]}
    assert sorted(rows) == ["bare", "disk", "inner", "lab", "quoted name"]
    assert rows["lab"] == {"name": "lab", "host": "lab.example", "user": "nerva", "port": 2222,
                           "identity_file": "~/.ssh/id_ed25519", "usable": True}
    assert (rows["disk"]["host"], rows["disk"]["user"]) == ("disk.example", "keeper")
    assert (rows["inner"]["usable"], rows["bare"]["usable"]) == (False, True)
    assert not ran.exists(), "a Match exec line was run"


def test_the_folder_and_profile_of_a_far_hub_are_checked_before_they_are_kept(hub):  # noqa: F811
    ssh = {"host": "10.9.8.7", "user": "nerva"}
    for bad in ("relative", "~", "/", "~other/nerva", "/a'b", "/a$(x)", "/a`x`", "/a\nb", "//x"):
        said = hub.post(GW, json={"kind": "ssh", "label": "X", "ssh": {**ssh, "hub_dir": bad}})
        assert (said.status_code, said.json()["error"]) in ((422, "invalid_folder"), (422, "invalid_gateway")), bad
    for bad in ("-x", "a b", "../x"):
        said = hub.post(GW, json={"kind": "ssh", "label": "X", "ssh": {**ssh, "hub_dir": "~/n", "profile": bad}})
        assert said.status_code == 422, bad
    row = add(hub, kind="ssh", label="X", ssh={**ssh, "hub_dir": "~/my nerva/", "profile": "default"})
    assert (row["ssh"]["hub_dir"], row["ssh"]["profile"]) == ("~/my nerva", "")


def test_a_hub_without_a_saved_folder_is_never_started_from_here(hub):  # noqa: F811
    row = add(hub, kind="ssh", label="X", ssh={"host": "10.9.8.7", "user": "nerva"})
    said = hub.post(f"{GW}/{row['id']}/start")
    assert (said.status_code, said.json()["error"]) == (409, "start_off")
