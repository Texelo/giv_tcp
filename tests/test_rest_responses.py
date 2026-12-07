"""The REST responses file (restresponse.json).

REST and the read loop are different processes and both rewrote this file under a lock that only covers one process, so
two of them at once could leave it holding two JSON values. Every later read then failed: REST writes could not be
answered, and during a recovery pause the read loop retried the failing answer every second for as long as the queued
request stayed in the queue (seen 6-7 Dec 2026)."""
import json
import multiprocessing
import os

import pytest

from GivLUT import GivLUT

@pytest.fixture(autouse=True)
def response_file(tmp_path, monkeypatch):
    monkeypatch.setattr(GivLUT, "restresponse", str(tmp_path / "restresponse.json"))

def on_disk():
    with open(GivLUT.restresponse) as inp:
        return json.load(inp)

def test_a_response_is_taken_once():
    GivLUT.add_response("setChargeSlot", "ok")
    assert GivLUT.take_response("setChargeSlot") == "ok"
    assert GivLUT.take_response("setChargeSlot") is None
    assert on_disk() == []

def test_nothing_to_take_when_there_is_no_file():
    assert GivLUT.take_response("setChargeSlot") is None

def test_responses_for_other_commands_are_left_alone():
    GivLUT.add_response("setBatteryMode", "a")
    GivLUT.add_response("setChargeSlot", "b")
    assert GivLUT.take_response("setChargeSlot") == "b"
    assert on_disk() == [{"id": "setBatteryMode", "result": "a"}]

def test_the_oldest_response_for_a_command_is_taken_first():
    GivLUT.add_response("setChargeSlot", "first")
    GivLUT.add_response("setChargeSlot", "second")
    assert GivLUT.take_response("setChargeSlot") == "first"

def test_a_damaged_file_is_ignored_and_then_repaired():
    with open(GivLUT.restresponse, "w") as outp:
        outp.write('[{"id": "a", "result": "x"}] {"id": "b", "result": "y"}')     # as found on 7 Dec 2026
    assert GivLUT.take_response("a") is None
    GivLUT.add_response("setChargeSlot", "ok")
    assert on_disk() == [{"id": "setChargeSlot", "result": "ok"}]
    assert GivLUT.take_response("setChargeSlot") == "ok"

def test_a_file_that_is_not_a_list_is_ignored():
    with open(GivLUT.restresponse, "w") as outp:
        outp.write('{"id": "a"}')
    assert GivLUT.take_response("a") is None

def test_responses_nobody_collected_do_not_pile_up():
    for i in range(150):
        GivLUT.add_response("setChargeSlot", str(i))
    assert len(on_disk()) == 100
    assert GivLUT.take_response("setChargeSlot") == "50"

def _add_many(path, name, count):
    GivLUT.restresponse = path
    for i in range(count):
        GivLUT.add_response(name, str(i))

def test_separate_processes_cannot_corrupt_the_file():
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_add_many, args=(GivLUT.restresponse, "cmd%d" % n, 20)) for n in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(60)
        assert p.exitcode == 0
    responses = on_disk()                       # valid JSON, nothing lost
    assert len(responses) == 80
    for n in range(4):
        assert [r["result"] for r in responses if r["id"] == "cmd%d" % n] == [str(i) for i in range(20)]

def test_no_temporary_files_are_left_behind():
    GivLUT.add_response("setChargeSlot", "ok")
    GivLUT.take_response("setChargeSlot")
    left = [f for f in os.listdir(os.path.dirname(GivLUT.restresponse)) if f.endswith(".tmp")]
    assert left == []
