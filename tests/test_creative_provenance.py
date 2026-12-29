"""0.47 Creative Asset Pipeline — content-addressed provenance chain.

Tamper-evident lineage over a plan_pipeline() result: parent-linked records, stable SHA-256
fingerprints (dedup/verify without storing content), cycle-guarded lineage walk. The plan carries
its chain through the route, a rendered video keeps it, and the hub says what no longer matches:
those tests drive the routes, the queue and ffmpeg through the ``studio`` of the render tests.
"""
import copy
import hashlib
import shutil
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from core.creative import pipeline as cp  # noqa: E402
from core.creative import provenance as pv  # noqa: E402

from agents.core.creative import render_job  # noqa: E402
from tests.test_h516_creative_render import _png, clips, studio  # noqa: E402, F401 — the hub's routes over real stores
from tests.test_hermes_video_generation import video  # noqa: E402, F401

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="local ffmpeg and ffprobe not installed")
STAGES = ["script", "image_prompts", "render", "assemble", "export"]
BRIEF = {"goal": "launch teaser", "format": "short-video", "platforms": ["youtube", "readme"], "inputs": ["README.md"],
         "base_lang": "en", "target_langs": ["ro"],
         "scenes": [{"id": "hook", "seconds": 1.5, "caption": "Meet Nerva"}, {"id": "close", "seconds": 1, "transition": "dissolve"}]}


def _plan():
    return cp.plan_pipeline({"goal": "launch teaser", "platforms": ["youtube", "readme"]})


def test_chain_is_parent_linked_and_ordered():
    chain = pv.build_chain(_plan())
    assert [r["stage"] for r in chain] == ["script", "image_prompts", "render", "assemble", "export"]
    assert chain[0]["parent_id"] is None
    # each record's parent is the previous record's id
    for prev, cur in zip(chain, chain[1:], strict=False):
        assert cur["parent_id"] == prev["id"]
    assert all(r["generated"] is False for r in chain)


def test_fingerprint_is_deterministic_and_verifies():
    plan = _plan()
    chain = pv.build_chain(plan)
    # same plan → identical hashes (no clock/randomness)
    assert [r["content_hash"] for r in pv.build_chain(plan)] == [r["content_hash"] for r in chain]
    # a record verifies against its own stage, and fails against a tampered one
    stages = {s["id"]: s for s in plan["stages"]}
    rec = chain[0]
    assert pv.verify(rec, stages["script"], plan) is True
    tampered = dict(stages["script"])
    tampered["generator"] = "evil"
    assert pv.verify(rec, tampered, plan) is False


def test_lineage_walks_child_to_root_and_is_cycle_safe():
    chain = pv.build_chain(_plan())
    export_id = chain[-1]["id"]
    walk = pv.lineage(chain, export_id)
    assert walk[0] == export_id and walk[-1] == chain[0]["id"]   # export → … → script
    assert len(walk) == len(chain)
    # inject a cycle → still terminates
    cyc = [dict(r) for r in chain]
    cyc[0]["parent_id"] = cyc[-1]["id"]
    out = pv.lineage(cyc, export_id)
    assert len(out) == len(set(out))                             # no id repeats


def test_empty_plan_yields_empty_chain():
    assert pv.build_chain({}) == []
    assert pv.lineage([], "nope") == []


# ── the chain a person sees ───────────────────────────────────────────────────


def _changed(origin):
    return [stage["stage"] for stage in origin["stages"] if not stage["matches"]]


@pytest.mark.parametrize("stage, change", [
    ("script", lambda plan: plan.update(goal="another goal")),
    ("script", lambda plan: plan["storyboard"]["localization"]["tracks"][0]["cues"][0].update(text="Buy now")),
    ("image_prompts", lambda plan: plan["stages"][1].update(generator="somebody")),
    ("render", lambda plan: plan["storyboard"]["assembly"]["scenes"][1].update(seconds=9)),
    ("assemble", lambda plan: plan["storyboard"]["assembly"]["scenes"][1].update(transition="wipe")),
    ("assemble", lambda plan: plan["stages"][3].update(inputs=["<script>"])),
    ("export", lambda plan: plan["exports"][0].update(width=1)),
])
def test_a_changed_stage_no_longer_matches_and_the_others_do(stage, change):
    plan = cp.plan_pipeline(BRIEF)
    chain = copy.deepcopy(plan["provenance"]["chain"])
    assert _changed({"stages": pv.compare(chain, plan)}) == []
    change(plan)
    assert _changed({"stages": pv.compare(chain, plan)}) == [stage]
    assert pv.plan_id(pv.build_chain(plan)) != plan["provenance"]["plan_id"]        # and the plan has another name


def test_a_record_that_was_taken_out_or_linked_elsewhere_is_noticed():
    plan = cp.plan_pipeline(BRIEF)
    chain = plan["provenance"]["chain"]
    assert _changed({"stages": pv.compare([r for r in chain if r["stage"] != "render"], plan)}) == ["render", "assemble"]
    assert _changed({"stages": pv.compare([*chain[:4], {**chain[4], "parent_id": chain[0]["id"]}], plan)}) == ["export"]
    assert _changed({"stages": pv.compare([], plan)}) == STAGES


def test_the_plan_of_the_route_carries_one_linked_record_for_each_stage(studio):  # noqa: F811
    plan = studio.client.post("/api/creative/plan", json=BRIEF).json()
    chain = plan["provenance"]["chain"]
    assert [record["stage"] for record in chain] == [stage["id"] for stage in plan["stages"]] == STAGES
    assert [record["parent_id"] for record in chain] == [None, *(record["id"] for record in chain[:-1])]
    assert all(pv.verify(record, stage, plan) for record, stage in zip(chain, plan["stages"], strict=True))
    # The same brief gives the same name, and another caption another one.
    again = studio.client.post("/api/creative/plan", json=BRIEF).json()
    assert again["provenance"] == plan["provenance"] and plan["provenance"]["plan_id"].startswith("plan-")
    other = {**BRIEF, "scenes": [{**BRIEF["scenes"][0], "caption": "Buy now"}, BRIEF["scenes"][1]]}
    assert studio.client.post("/api/creative/plan", json=other).json()["provenance"]["plan_id"] != plan["provenance"]["plan_id"]


@needs_ffmpeg
async def test_the_finished_video_names_its_plan_and_says_what_no_longer_matches(studio):  # noqa: F811
    plan = studio.client.post("/api/creative/plan", json=BRIEF).json()["provenance"]
    red, blue = studio.keep(_png("red")), studio.keep(_png("blue"))
    job = studio.ask(*({**scene, "source": source} for scene, source in zip(BRIEF["scenes"], (red, blue), strict=True)),
                     brief=BRIEF, target_langs=["ro"])
    assert job["provenance"]["plan_id"] == plan["plan_id"] and job["provenance"]["matches"] is True
    assert job["provenance"]["files"] is job["provenance"]["video"] is None               # nothing was made yet
    await studio.answer()

    done = studio.state(job)
    origin = done["provenance"]
    [row] = studio.rendered()
    assert done["state"] == "done" and done["video"]["plan_id"] == plan["plan_id"], done
    assert row["meta"]["plan"] == {"id": plan["plan_id"], "goal": "launch teaser", "chain": plan["chain"]}
    assert origin["matches"] is origin["video"] is True and _changed(origin) == []
    assert [(item["scene"], item["media"], item["matches"]) for item in origin["files"]] == [("hook", red, True), ("close", blue, True)]

    # The storyboard's record is changed after the video was made.
    jobs = render_job.RenderJobs.of(studio.orch)
    record = jobs._load(job["id"])
    changed = copy.deepcopy(record)
    changed["scenes"][0]["caption"] = "Buy now"
    jobs._save(changed)
    assert _changed(studio.state(job)["provenance"]) == ["script"] and studio.state(job)["provenance"]["matches"] is False
    assert _changed(studio.client.get("/api/creative/render").json()["renders"][0]["provenance"]) == ["script"]
    jobs._save(record)
    assert studio.state(job)["provenance"]["matches"] is True
    # A picture is another one, then the video itself is.
    Path(studio.catalog.get(blue)["path"]).write_bytes(_png("green"))
    origin = studio.state(job)["provenance"]
    assert [item["matches"] for item in origin["files"]] == [True, False] and origin["video"] is True and origin["matches"] is False
    Path(row["path"]).write_bytes(b"another file")
    assert studio.state(job)["provenance"]["video"] is False
    # Without its row there is no video in the store; the plan is still named.
    studio.catalog.remove(row["id"])
    origin = studio.state(job)["provenance"]
    assert origin["plan_id"] == plan["plan_id"] and origin["video"] is origin["matches"] is False


@needs_ffmpeg
def test_scenes_changed_after_the_plan_are_named_stage_by_stage(studio):  # noqa: F811
    red = studio.keep(_png("red"))
    job = studio.ask({"id": "hook", "source": red, "seconds": 1.5, "caption": "Meet Nerva"},
                     {"id": "close", "source": red, "seconds": 2, "transition": "dissolve"}, brief=BRIEF, target_langs=["ro"])
    assert _changed(job["provenance"]) == ["render", "assemble"] and job["provenance"]["matches"] is False
    # The same scenes from another plan are not the same request.
    same = {"id": "close", "source": red, "seconds": 2}
    first, second = studio.ask(same), studio.ask(same, brief={"goal": "another plan"})
    assert first["id"] != second["id"] and studio.ask(same, brief={"goal": "another plan"})["id"] == second["id"]


@needs_ffmpeg
def test_a_storyboard_without_a_plan_names_the_plan_of_its_own_scenes(studio):  # noqa: F811
    job = studio.ask({"source": studio.keep(_png("red")), "seconds": 1.23456, "caption": " Hi "})
    plan = studio.client.post("/api/creative/plan", json={"goal": "Launch teaser", "scenes": [{"seconds": 1.23456, "caption": " Hi "}]}).json()
    assert job["provenance"]["plan_id"] == plan["provenance"]["plan_id"] and job["provenance"]["matches"] is True


@needs_ffmpeg
async def test_a_render_card_from_before_plans_were_kept_still_runs_and_names_no_plan(studio):  # noqa: F811
    job = studio.ask({"source": studio.keep(_png("red")), "seconds": 1})
    jobs = render_job.RenderJobs.of(studio.orch)
    record = jobs._load(job["id"])
    await studio.answer("reject")
    for name in ("plan", "brief"):
        record.pop(name)
    record["render"] = None
    jobs._save(record)
    assert studio.go_on(job)["provenance"] is None
    await studio.answer()
    done = studio.state(job)
    assert done["state"] == "done" and done["provenance"] is None and "plan" not in studio.rendered()[0]["meta"]


@needs_ffmpeg
async def test_the_card_binds_the_plan_the_video_will_name(studio):  # noqa: F811
    job = studio.ask({"source": studio.keep(_png("red")), "seconds": 1}, brief=BRIEF)
    jobs = render_job.RenderJobs.of(studio.orch)
    record = jobs._load(job["id"])
    record["plan"]["id"] = "plan-" + hashlib.sha256(b"another").hexdigest()[:16]
    jobs._save(record)
    await studio.answer()
    ended = studio.state(job)
    assert ended["state"] == "stopped" and "not the one on the card" in ended["why"] and studio.rendered() == []


@needs_ffmpeg
def test_the_longest_plan_fits_beside_its_video_and_a_larger_one_is_refused_before_a_card(studio):  # noqa: F811
    from agents.core.media_catalog import _MAX_META_BYTES

    red = studio.keep(_png("red"))
    long = {**BRIEF, "goal": "\u754c" * 500, "platforms": ["youtube", "instagram", "readme"], "inputs": ["x" * 60_000]}
    job = studio.ask(*[{"source": red, "seconds": 1}] * 32, brief=long)
    record = render_job.RenderJobs.of(studio.orch)._load(job["id"])
    kept = {"plan": record["plan"], "inputs": [f"{red} {'0' * 64}"] * 32}
    assert len(studio.catalog._encoded_json(kept, label="meta")) < _MAX_META_BYTES - 2048
    refused = studio.ask({"source": red, "seconds": 1}, brief={**long, "inputs": ["x" * 70_000]}, status=422)
    assert refused["reason"] == "plan_too_large" and len(studio.cards()) == 1
