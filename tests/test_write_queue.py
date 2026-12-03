"""The write request queue.

Predbat retries the same REST write every ~30s while the inverter is slow to answer, and each retry used to be queued
as well. When the queue got long the read loop took so long to work through it that the watchdog killed it, and as the
queue was only emptied at the end, the whole thing ran again after every restart: on 1 Dec 2026 about 860 requests
became ~9,900 register-write commands. A request now replaces an earlier queued one that sets the same thing, and each
command leaves the queue before it runs."""
import asyncio
import os
import types

import pytest

import read
from GivLUT import GivLUT

ECO = {"mode": "Eco"}
EXPORT = {"mode": "Timed Export"}

@pytest.fixture(autouse=True)
def queue_file(tmp_path, monkeypatch):
    monkeypatch.setattr(GivLUT, "writerequests", str(tmp_path / "writerequests.pkl"))
    monkeypatch.setattr(read, "WRITE_COMMAND_GAP", 0)

def queued():
    return GivLUT.load_pickle(GivLUT.writerequests) if os.path.exists(GivLUT.writerequests) else []

def test_same_request_replaces_the_earlier_one():
    for _ in range(5):
        GivLUT.enqueue_write("setBatteryMode", ECO, True)
    assert queued() == [["setBatteryMode", ECO, True]]

def test_the_last_value_wins():
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    GivLUT.enqueue_write("setBatteryMode", EXPORT, True)
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    assert queued() == [["setBatteryMode", ECO, True]]

def test_the_newest_request_decides_whether_a_reply_is_expected():
    GivLUT.enqueue_write("setBatteryMode", ECO, False)      # MQTT
    GivLUT.enqueue_write("setBatteryMode", EXPORT, True)    # then a REST caller who is waiting
    assert queued() == [["setBatteryMode", EXPORT, True]]

def test_each_slot_is_a_separate_setting():
    GivLUT.enqueue_write("setChargeSlot", {"slot": 1, "start": "01:00", "finish": "02:00"}, True)
    GivLUT.enqueue_write("setChargeSlot", {"slot": 2, "start": "03:00", "finish": "04:00"}, True)
    GivLUT.enqueue_write("setChargeSlot", {"slot": 1, "start": "01:30", "finish": "02:00"}, True)
    assert queued() == [["setChargeSlot", {"slot": 2, "start": "03:00", "finish": "04:00"}, True],
                        ["setChargeSlot", {"slot": 1, "start": "01:30", "finish": "02:00"}, True]]

def test_a_slot_with_a_target_is_not_replaced_by_one_without():
    # the first also sets the charge target, which the second does not, so dropping it would lose that write
    with_target = {"slot": 1, "start": "01:00", "finish": "02:00", "chargeToPercent": "80"}
    without = {"slot": 1, "start": "01:30", "finish": "02:00"}
    GivLUT.enqueue_write("setChargeSlot", with_target, True)
    GivLUT.enqueue_write("setChargeSlot", without, True)
    assert queued() == [["setChargeSlot", with_target, True], ["setChargeSlot", without, True]]

def test_commands_that_are_not_plain_settings_are_never_merged():
    GivLUT.enqueue_write("forceCharge", {"duration": "30"}, True)
    GivLUT.enqueue_write("forceCharge", {"duration": "30"}, True)
    GivLUT.enqueue_write("FCResume", {"chargeRate": 3000}, False)
    GivLUT.enqueue_write("FCResume", {"chargeRate": 3000}, False)
    assert len(queued()) == 4

def test_unrelated_settings_between_do_not_stop_a_merge():
    GivLUT.enqueue_write("setChargeRate", {"chargeRate": "2500"}, True)
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    GivLUT.enqueue_write("setChargeRate", {"chargeRate": "3000"}, True)
    assert queued() == [["setBatteryMode", ECO, True], ["setChargeRate", {"chargeRate": "3000"}, True]]

def test_a_command_between_is_a_barrier():
    # Eco, then a force charge, then Eco again: the first Eco happens before the force charge, so it is kept
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    GivLUT.enqueue_write("forceCharge", {"duration": "30"}, True)
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    assert [c[0] for c in queued()] == ["setBatteryMode", "forceCharge", "setBatteryMode"]

def test_queue_write_and_mqtt_style_plain_payloads_merge_too():
    GivLUT.queue_write("setBatteryReserve", "10")
    GivLUT.queue_write("setBatteryReserve", "20")
    assert queued() == [["setBatteryReserve", "20", False]]

def test_pop_takes_commands_in_order_and_removes_the_file_when_empty():
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    GivLUT.enqueue_write("forceCharge", {"duration": "30"}, True)
    assert GivLUT.pop_write()[0] == "setBatteryMode"
    assert [c[0] for c in queued()] == ["forceCharge"]
    assert GivLUT.pop_write()[0] == "forceCharge"
    assert not os.path.exists(GivLUT.writerequests)
    assert GivLUT.pop_write() is None

class Recorder:
    def __init__(self, monkeypatch, names, on_run=None):
        self.ran = []
        for name in names:
            async def command(device, payload, readloop, name=name):
                self.ran.append((name, payload))
                if on_run:
                    on_run(name, payload)
                return "{'result': 'ok'}"
            monkeypatch.setattr(read.write, name, command, raising=False)
        monkeypatch.setattr(read, "restRespond", lambda command, result: None)

def client():
    return types.SimpleNamespace(plant=types.SimpleNamespace(
        capabilities=types.SimpleNamespace(is_ems=False), inverter=object(), ems=object()))

def run(coro):
    return asyncio.run(coro)

def test_a_retry_storm_is_a_handful_of_writes(monkeypatch):
    # 1 Dec: ~860 requests, almost all the same few, queued while the inverter was slow to answer
    rec = Recorder(monkeypatch, ["setBatteryMode", "setDischargeSlot", "setChargeSlot", "forceCharge"])
    for i in range(400):
        GivLUT.enqueue_write("setBatteryMode", ECO, True)
        GivLUT.enqueue_write("setDischargeSlot", {"slot": 1, "start": "22:35", "finish": "05:01"}, True)
        GivLUT.enqueue_write("setChargeSlot", {"slot": 1, "start": "23:30", "finish": "00:50"}, True)
    assert len(queued()) == 3
    run(read.processWriteRequests(client()))
    assert len(rec.ran) == 3
    assert not os.path.exists(GivLUT.writerequests)

def test_commands_that_ran_are_not_run_again_if_the_loop_is_killed(monkeypatch):
    # The watchdog kills the read loop part way through the queue. Whatever it did not reach is still queued; whatever
    # it ran (or was running) must not be run again after the restart
    def die_on_second(name, payload):
        if name == "forceCharge":
            raise asyncio.CancelledError()        # not an Exception, so nothing in the loop swallows it
    rec = Recorder(monkeypatch, ["setBatteryMode", "forceCharge", "setChargeRate"], on_run=die_on_second)
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    GivLUT.enqueue_write("forceCharge", {"duration": "30"}, True)
    GivLUT.enqueue_write("setChargeRate", {"chargeRate": "2500"}, True)
    with pytest.raises(asyncio.CancelledError):
        run(read.processWriteRequests(client()))
    assert [c[0] for c in rec.ran] == ["setBatteryMode", "forceCharge"]
    assert queued() == [["setChargeRate", {"chargeRate": "2500"}, True]]
    run(read.processWriteRequests(client()))            # the restarted loop
    assert [c[0] for c in rec.ran] == ["setBatteryMode", "forceCharge", "setChargeRate"]
    assert not os.path.exists(GivLUT.writerequests)

def test_commands_that_arrive_while_running_are_run_in_the_same_pass(monkeypatch):
    def add_one(name, payload):
        if name == "setBatteryMode" and payload == ECO:
            GivLUT.enqueue_write("setBatteryMode", EXPORT, True)     # same setting, arrives mid-run
            GivLUT.enqueue_write("setChargeRate", {"chargeRate": "2500"}, True)
    rec = Recorder(monkeypatch, ["setBatteryMode", "setChargeRate"], on_run=add_one)
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    assert run(read.processWriteRequests(client())) is False
    assert rec.ran == [("setBatteryMode", ECO), ("setBatteryMode", EXPORT), ("setChargeRate", {"chargeRate": "2500"})]
    assert not os.path.exists(GivLUT.writerequests)

def test_unknown_commands_are_skipped_and_the_rest_still_run(monkeypatch):
    rec = Recorder(monkeypatch, ["setChargeRate"])
    GivLUT.enqueue_write("noSuchCommand", {}, False)
    GivLUT.enqueue_write("setChargeRate", {"chargeRate": "2500"}, False)
    run(read.processWriteRequests(client()))
    assert rec.ran == [("setChargeRate", {"chargeRate": "2500"})]

def test_an_error_while_running_clears_the_queue_as_before(monkeypatch):
    def fail(name, payload):
        raise RuntimeError("boom")
    Recorder(monkeypatch, ["setBatteryMode", "setChargeRate"], on_run=fail)
    GivLUT.enqueue_write("setBatteryMode", ECO, True)
    GivLUT.enqueue_write("setChargeRate", {"chargeRate": "2500"}, True)
    run(read.processWriteRequests(client()))
    assert not os.path.exists(GivLUT.writerequests)
