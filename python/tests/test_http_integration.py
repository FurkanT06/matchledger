"""Real TCP HTTP → Java → C++ → fsynced journal integration."""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import tempfile
import unittest

from matchledger_tools.generate import generate_commands
from matchledger_tools.oracle import ReferenceEngine, parse_command
from support import FAULT_CORE, Gateway, native_run, order


def wire_request(gateway, command):
    parts = command.split("\t")
    if parts[0] == "ADD":
        return gateway.post("/v1/orders", order(parts[1], parts[2], parts[3], int(parts[4]), int(parts[5]), parts[6]))
    if parts[0] == "CANCEL":
        return gateway.post("/v1/cancels", {"request_id": parts[1], "order_id": parts[2]})
    raise ValueError("Only generated mutations belong in this HTTP fixture.")


class HttpIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="matchledger-http-")
        self.addCleanup(self.directory.cleanup)
        self.journal = Path(self.directory.name) / "http journal.log"
        self.gateway = Gateway(self.journal)
        self.addCleanup(self.gateway.stop)

    def test_real_price_time_matching_cancel_and_reopen(self):
        commands = [
            "ADD\tr1\tfirst\tSELL\t100\t4\tGTC",
            "ADD\tr2\tsecond\tSELL\t100\t7\tGTC",
            "ADD\tr3\tworse\tSELL\t105\t8\tGTC",
            "ADD\tr4\tbuyer\tBUY\t105\t13\tIOC",
            "CANCEL\tr5\tworse",
        ]
        reference = ReferenceEngine()
        for command in commands:
            status, actual, _ = wire_request(self.gateway, command)
            self.assertEqual(status, 200)
            self.assertEqual(actual, reference.handle(command))
        status, stats, _ = self.gateway.get("/v1/stats")
        self.assertEqual(status, 200)
        self.assertEqual(stats, reference.handle("STATS"))
        self.assertEqual(stats["trades"], 3)
        self.assertEqual(stats["matched_quantity"], 13)
        self.assertEqual(stats["cancelled_quantity"], 6)
        self.gateway.stop()
        with Gateway(self.journal) as reopened:
            self.assertTrue(reopened.health["durable"])
            self.assertEqual(reopened.get("/v1/stats")[1], stats)
            self.assertEqual(wire_request(reopened, commands[3])[1], reference.handle(commands[3]))
            self.assertEqual(reopened.get("/v1/stats")[1], stats)

    def test_generated_mutations_match_independent_model_over_real_http(self):
        commands, _ = generate_commands(seed=711, steps=120)
        commands = [line for line in commands if (parsed := parse_command(line)) is not None and parsed[0] in {"ADD", "CANCEL"}]
        reference = ReferenceEngine()
        for number, command in enumerate(commands):
            with self.subTest(step=number):
                expected = reference.handle(command)
                status, actual, _ = wire_request(self.gateway, command)
                self.assertEqual(actual, expected)
                expected_status = 200 if expected["ok"] else 404 if expected["code"] in {"UNKNOWN_ORDER", "ORDER_NOT_ACTIVE"} else 409
                self.assertEqual(status, expected_status)
        self.assertEqual(self.gateway.get("/v1/book?depth=100")[1], reference.handle("BOOK\t100"))
        self.assertEqual(self.gateway.get("/v1/stats")[1], reference.handle("STATS"))

    def test_concurrent_identical_requests_execute_once(self):
        payload = order("same-request", "same-order", "BUY", 100, 11)
        with ThreadPoolExecutor(max_workers=16) as pool:
            responses = list(pool.map(lambda _: self.gateway.post("/v1/orders", payload), range(16)))
        self.assertTrue(all(status == 200 for status, _, _ in responses))
        outcomes = [result for _, result, _ in responses]
        self.assertEqual(sum(not outcome["replayed"] for outcome in outcomes), 1)
        self.assertEqual({outcome["sequence"] for outcome in outcomes}, {1})
        stats = self.gateway.get("/v1/stats")[1]
        self.assertEqual(stats["recorded_requests"], 1)
        self.assertEqual(stats["active_orders"], 1)
        self.assertEqual(stats["open_quantity"], 11)

    def test_concurrent_unique_requests_have_one_reconstructable_sequence(self):
        payloads = [order(f"r-{i}", f"o-{i}", "BUY" if i % 2 else "SELL", 100 + i % 3, i % 7 + 1, "GTC") for i in range(32)]
        with ThreadPoolExecutor(max_workers=16) as pool:
            responses = list(pool.map(lambda payload: self.gateway.post("/v1/orders", payload), payloads))
        reference = ReferenceEngine()
        ordered = sorted(zip(payloads, responses), key=lambda pair: pair[1][1]["sequence"])
        self.assertEqual([response[1]["sequence"] for _, response in ordered], list(range(1, 33)))
        for payload, (status, actual, _) in ordered:
            self.assertEqual(status, 200)
            command = f"ADD\t{payload['request_id']}\t{payload['order_id']}\t{payload['side']}\t{payload['price']}\t{payload['quantity']}\t{payload['time_in_force']}"
            self.assertEqual(actual, reference.handle(command))
        self.assertEqual(self.gateway.get("/v1/stats")[1], reference.handle("STATS"))
        self.assertEqual(self.gateway.get("/v1/book?depth=100")[1], reference.handle("BOOK\t100"))

    def test_conflicting_request_and_terminal_order_have_explicit_status(self):
        payload = order()
        self.assertEqual(self.gateway.post("/v1/orders", payload)[0], 200)
        status, result, _ = self.gateway.post("/v1/orders", {**payload, "quantity": 11})
        self.assertEqual((status, result["code"]), (409, "REQUEST_CONFLICT"))
        self.assertEqual(self.gateway.get("/v1/orders/o1")[1]["order"]["remaining"], 10)
        self.assertEqual(self.gateway.post("/v1/cancels", {"request_id": "cancel", "order_id": "o1"})[0], 200)
        status, result, _ = self.gateway.get("/v1/orders/o1")
        self.assertEqual((status, result["code"]), (404, "ORDER_NOT_ACTIVE"))
        status, result, _ = self.gateway.get("/v1/orders/never-existed")
        self.assertEqual((status, result["code"]), (404, "UNKNOWN_ORDER"))

    def test_json_schema_duplicates_utf8_and_integer_boundaries_do_not_mutate(self):
        bad = [
            b'{"request_id":"a","request_id":"b"}', b'{} trailing', b'{"x":"\xff"}',
            b'[]', b'null', b'{"request_id":true}',
            json.dumps({**order(), "price": 1.5}).encode(),
            json.dumps({**order(), "price": 0}).encode(),
            json.dumps({**order(), "quantity": 1000001}).encode(),
            json.dumps({**order(), "price": 10 ** 100}).encode(),
            json.dumps({**order(), "side": "buy"}).encode(),
            json.dumps({**order(), "unknown": 1}).encode(),
            json.dumps({**order(), "order_id": "bad\tidentity"}).encode(),
            ("[" * 40 + "0" + "]" * 40).encode(),
        ]
        for payload in bad:
            with self.subTest(payload=payload[:60]):
                status, result, _ = self.gateway.post("/v1/orders", raw=payload, headers={"Content-Type": "application/json"})
                self.assertEqual(status, 400)
                self.assertFalse(result["ok"])
        self.assertEqual(self.gateway.get("/v1/stats")[1]["sequence"], 0)

    def test_content_type_routes_methods_query_bounds_and_headers(self):
        self.assertEqual(self.gateway.post("/v1/orders", raw=b"{}", headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.gateway.get("/missing")[0], 404)
        self.assertEqual(self.gateway.get("/v1/orders")[0], 405)
        for path in ("/v1/book?depth=0", "/v1/book?depth=101", "/v1/book?depth=1&depth=2", "/v1/book?unknown=1"):
            self.assertEqual(self.gateway.get(path)[0], 400)
        status, _, headers = self.gateway.get("/v1/stats")
        self.assertEqual(status, 200)
        normalized = {key.lower(): value for key, value in headers.items()}
        self.assertEqual(normalized["x-content-type-options"], "nosniff")
        self.assertIn("no-store", normalized["cache-control"])

    def test_complete_body_byte_limit_including_chunked_encoding(self):
        valid = json.dumps(order()).encode()
        exact = valid + b" " * (8192 - len(valid))
        status, response, _ = self.gateway.post("/v1/orders", raw=exact, headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertTrue(response["ok"])
        status, response, _ = self.gateway.post("/v1/orders", raw=exact + b" ", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 413)
        connection = http.client.HTTPConnection("127.0.0.1", self.gateway.port, timeout=5)
        try:
            connection.putrequest("POST", "/v1/orders")
            connection.putheader("Content-Type", "application/json")
            connection.putheader("Transfer-Encoding", "chunked")
            connection.endheaders()
            for chunk in (exact[:4096], exact[4096:], b" "):
                connection.send(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            connection.send(b"0\r\n\r\n")
            response = connection.getresponse()
            self.assertEqual(response.status, 413)
            self.assertFalse(json.loads(response.read())["ok"])
        finally:
            connection.close()
        self.assertEqual(self.gateway.get("/v1/stats")[1]["sequence"], 1)

    def test_deadline_header_bounds_and_health_metrics_are_real(self):
        for timeout in ("0", "30001", "abc"):
            self.assertEqual(self.gateway.post("/v1/orders", order(), headers={"X-Request-Timeout-Ms": timeout})[0], 400)
        self.assertTrue(self.gateway.get("/health")[1]["durable"])
        self.assertEqual(self.gateway.post("/v1/orders", order())[0], 200)
        status, metrics, _ = self.gateway.get("/metrics")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(metrics["accepted"], 1)
        self.assertGreaterEqual(metrics["completed"], 1)
        self.assertLessEqual(metrics["queue_size"], metrics["queue_capacity"])

    def test_shutdown_releases_native_writer_lock(self):
        self.assertEqual(self.gateway.post("/v1/orders", order())[0], 200)
        self.gateway.stop()
        result, responses = native_run(["STATS"], journal=self.journal)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(responses[1]["sequence"], 1)


class HttpCrashTests(unittest.TestCase):
    def test_commit_without_response_is_recovered_and_retry_is_idempotent(self):
        with tempfile.TemporaryDirectory(prefix="matchledger-http-crash-") as directory:
            journal = Path(directory) / "crash.journal"
            fault = {"MATCHLEDGER_FAULT_POINT": "after_sync", "MATCHLEDGER_FAULT_REQUEST": "lost-response"}
            with Gateway(journal, binary=FAULT_CORE, env=fault) as gateway:
                self.assertEqual(gateway.post("/v1/orders", order("maker-request", "maker", "SELL", 100, 5))[0], 200)
                status, result, _ = gateway.post("/v1/orders", order("lost-response", "taker", "BUY", 100, 3))
                self.assertEqual(status, 503)
                self.assertEqual(result["outcome"], "unknown")
                self.assertTrue(result["retry_same_request"])
                self.assertFalse(gateway.get("/health")[1]["ready"])
            with Gateway(journal) as recovered:
                stats = recovered.get("/v1/stats")[1]
                self.assertEqual(stats["matched_quantity"], 3)
                self.assertEqual(stats["trades"], 1)
                status, result, _ = recovered.post("/v1/orders", order("lost-response", "taker", "BUY", 100, 3))
                self.assertEqual(status, 200)
                self.assertTrue(result["replayed"])
                self.assertEqual(result["sequence"], 2)
                self.assertEqual(recovered.get("/v1/stats")[1], stats)


if __name__ == "__main__":
    unittest.main()
