"""Run each scenario on a fresh three-process cluster using ephemeral ports."""

from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest

from common import request
from run_lab import running


class SagaTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.lab = self.enterContext(running(root))

    def get(self, service, path):
        status, result = request(self.lab.address[service], path)
        self.assertEqual(status, 200, result)
        return result

    def snapshot(self, key):
        return self.get("booking", "/bookings/" + key)

    def slots(self):
        return self.get("slots", "/slots")

    def wallets(self):
        return self.get("credits", "/wallets")

    def test_repeat_request_is_read_only_and_keys_bind_to_payload(self):
        status, booking = self.lab.submit("A")
        self.assertEqual(201, status)
        self.assertEqual(["RESERVING", "AUTHORIZING", "CONFIRMED"], booking["events"])
        self.assertEqual((200, booking), self.lab.submit("A"))
        self.assertEqual((200, booking), self.lab.resume("A"))
        for change in ({"slot": "noon"}, {"wallet": "green"}, {"fault": "authorize"}):
            self.assertEqual(409, self.lab.submit("A", **change)[0])
        self.assertEqual({"dawn": "A"}, self.slots())
        self.assertEqual(0, self.wallets()["blue"])

    def test_explicit_decline_frees_the_place(self):
        _, declined = self.lab.submit("A", wallet="empty")
        self.assertEqual(["RELEASING", "DECLINED"], declined["events"][-2:])
        self.assertEqual({}, self.slots())
        self.assertEqual("CONFIRMED", self.lab.submit("B")[1]["state"])

    def test_lost_authorization_survives_restarting_every_process(self):
        status, booking = self.lab.submit("A", fault="authorize")
        self.assertEqual((202, "AUTHORIZING"), (status, booking["state"]))
        self.assertEqual(0, self.wallets()["blue"])
        self.assertEqual((status, booking), self.lab.submit("A", fault="authorize"))
        for role in ("booking", "credits", "slots"):
            self.lab.stop(role)
        for role in ("slots", "credits", "booking"):
            self.lab.start(role)
        self.assertEqual([{"booking": "A", "state": "AUTHORIZING"}], self.get("booking", "/pending"))
        self.assertEqual("CONFIRMED", self.lab.resume("A")[1]["state"])
        self.assertEqual([], self.get("booking", "/pending"))
        self.assertEqual({"dawn": "A"}, self.slots())
        self.assertEqual(0, self.wallets()["blue"])

    def test_delayed_compensation_cannot_cancel_a_new_booking(self):
        _, view = self.lab.submit("A", wallet="empty", fault="release")
        self.assertEqual("RELEASING", view["state"])
        self.assertEqual({}, self.slots())
        self.assertEqual("CONFIRMED", self.lab.submit("B")[1]["state"])
        self.assertEqual("DECLINED", self.lab.resume("A")[1]["state"])
        self.assertEqual({"dawn": "B"}, self.slots())
        # A delayed reserve command replays its historical decision without reactivation.
        result = request(self.lab.address["slots"], "/reserve", {"booking": "A", "slot": "dawn"})
        self.assertEqual((200, {"result": "reserved"}), result)
        self.assertEqual({"dawn": "B"}, self.slots())

    def test_unknown_reserve_result_never_reaches_wallet_until_resume(self):
        status, view = self.lab.submit("A", fault="reserve")
        self.assertEqual((202, "RESERVING"), (status, view["state"]))
        self.assertEqual({"dawn": "A"}, self.slots())
        self.assertEqual("FULL", self.lab.submit("B", wallet="green")[1]["state"])
        self.assertEqual({"blue": 1, "green": 1, "empty": 0}, self.wallets())
        self.assertEqual("CONFIRMED", self.lab.resume("A")[1]["state"])

    def test_unavailable_service_is_not_a_decline(self):
        self.lab.stop("credits")
        status, view = self.lab.submit("A")
        self.assertEqual((202, "AUTHORIZING"), (status, view["state"]))
        self.assertEqual({"dawn": "A"}, self.slots())
        self.lab.stop("booking")
        self.lab.start("credits")
        self.lab.start("booking")  # Discover the replacement credit service port.
        self.assertEqual("CONFIRMED", self.lab.resume("A")[1]["state"])

    def test_racing_calls_cannot_sell_one_place_twice(self):
        with ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(self.lab.submit, key, wallet=wallet)
                     for key, wallet in (("A", "blue"), ("B", "green"))]
            results = [call.result()[1] for call in calls]
        self.assertCountEqual(["CONFIRMED", "FULL"], [r["state"] for r in results])
        winner, = [r for r in results if r["state"] == "CONFIRMED"]
        self.assertEqual({"dawn": winner["booking"]}, self.slots())
        self.assertEqual(1, sum(self.wallets().values()))

    def test_two_slots_compete_for_the_same_last_credit(self):
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.lab.submit, "A", "dawn")
            second = pool.submit(self.lab.submit, "B", "noon")
            results = [call.result()[1] for call in (first, second)]
        self.assertCountEqual(["CONFIRMED", "DECLINED"], [r["state"] for r in results])
        winner, = [r for r in results if r["state"] == "CONFIRMED"]
        self.assertEqual({winner["slot"]: winner["booking"]}, self.slots())
        self.assertEqual(0, self.wallets()["blue"])

    def test_concurrent_recovery_records_one_transition(self):
        self.lab.submit("A", fault="authorize")
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(self.lab.resume, ["A"] * 4))
        self.assertEqual({(200, "CONFIRMED")}, {(s, r["state"]) for s, r in results})
        self.assertEqual(1, self.snapshot("A")["events"].count("CONFIRMED"))
        self.assertEqual(0, self.wallets()["blue"])

    def test_invalid_contracts_have_no_side_effects(self):
        host = self.lab.address["booking"]
        self.assertEqual(400, request(host, "/bookings", {})[0])
        self.assertEqual(400, self.lab.submit("bad.key")[0])
        self.assertEqual(400, self.lab.submit("A", slot="missing")[0])
        self.assertEqual(400, self.lab.submit("A", wallet="missing")[0])
        self.assertEqual(400, self.lab.submit("A", fault="missing")[0])
        self.assertEqual(413, self.lab.submit("A", wallet="x" * 2049)[0])
        self.assertEqual(404, self.lab.resume("A")[0])
        self.assertEqual([], self.get("booking", "/pending"))
        self.assertEqual({}, self.slots())

    def test_services_reject_reused_keys_with_different_targets(self):
        self.lab.submit("A")
        for service, path, field, value in (("slots", "/reserve", "slot", "noon"),
                                             ("credits", "/authorize", "wallet", "green")):
            status, _ = request(self.lab.address[service], path, {"booking": "A", field: value})
            self.assertEqual(409, status)
        self.assertEqual({"dawn": "A"}, self.slots())
        self.assertEqual(1, self.wallets()["green"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
