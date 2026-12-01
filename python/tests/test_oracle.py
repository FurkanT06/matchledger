"""Hand-calculated expectations for the independent reference model."""

import unittest

from matchledger_tools.differential import first_difference, strict_json
from matchledger_tools.generate import generate_commands
from matchledger_tools.oracle import ReferenceEngine, parse_command


class OracleTests(unittest.TestCase):
    def test_price_priority_fifo_and_maker_price(self):
        engine = ReferenceEngine()
        engine.handle("ADD\tr1\told-high\tSELL\t105\t3\tGTC")
        engine.handle("ADD\tr2\tcheap-first\tSELL\t100\t4\tGTC")
        engine.handle("ADD\tr3\tcheap-second\tSELL\t100\t5\tGTC")
        result = engine.handle("ADD\tr4\ttaker\tBUY\t110\t7\tGTC")
        self.assertEqual(result["status"], "FILLED")
        self.assertEqual(result["trades"], [
            {"maker_id": "cheap-first", "taker_id": "taker", "price": 100, "quantity": 4},
            {"maker_id": "cheap-second", "taker_id": "taker", "price": 100, "quantity": 3},
        ])
        self.assertEqual(engine.handle("BOOK\t1")["asks"], [{"price": 100, "quantity": 2, "orders": 1}])
        self.assertEqual(engine.handle("STATS")["open_quantity"], 5)

    def test_sell_taker_prefers_highest_bid_and_partial_gtc_rests(self):
        engine = ReferenceEngine()
        engine.handle("ADD\tr1\tlow\tBUY\t95\t4\tGTC")
        engine.handle("ADD\tr2\thigh\tBUY\t100\t3\tGTC")
        result = engine.handle("ADD\tr3\tseller\tSELL\t95\t10\tGTC")
        self.assertEqual([(t["maker_id"], t["price"], t["quantity"]) for t in result["trades"]],
                         [("high", 100, 3), ("low", 95, 4)])
        self.assertEqual((result["status"], result["filled"], result["remaining"]),
                         ("PARTIALLY_FILLED", 7, 3))
        self.assertEqual(engine.handle("ORDER\tseller")["order"], {
            "order_id": "seller", "side": "SELL", "price": 95, "remaining": 3, "arrival_sequence": 3})

    def test_ioc_expiry_cancel_and_conservation(self):
        engine = ReferenceEngine()
        engine.handle("ADD\tr1\tbid\tBUY\t100\t5\tGTC")
        result = engine.handle("ADD\tr2\tsell\tSELL\t99\t8\tIOC")
        self.assertEqual((result["status"], result["filled"], result["remaining"], result["expired"]),
                         ("PARTIALLY_FILLED_EXPIRED", 5, 0, 3))
        expired = engine.handle("ADD\tr3\tioc\tBUY\t80\t7\tIOC")
        self.assertEqual((expired["status"], expired["expired"]), ("EXPIRED", 7))
        engine.handle("ADD\tr4\topen\tBUY\t90\t11\tGTC")
        cancelled = engine.handle("CANCEL\tr5\topen")
        self.assertEqual((cancelled["status"], cancelled["cancelled"]), ("CANCELLED", 11))
        stats = engine.handle("STATS")
        self.assertEqual((stats["submitted_quantity"], stats["matched_quantity"], stats["expired_quantity"],
                          stats["cancelled_quantity"], stats["open_quantity"]), (31, 5, 10, 11, 0))
        engine.check_invariants()

    def test_identical_retry_returns_original_sequence_detached_from_caller(self):
        engine = ReferenceEngine()
        command = "ADD\tr1\to1\tBUY\t100\t4\tGTC"
        original = engine.handle(command)
        engine.handle("CANCEL\tr2\to1")
        original["remaining"] = 999
        retry = engine.handle(command)
        self.assertEqual((retry["sequence"], retry["remaining"], retry["replayed"]), (1, 4, True))
        self.assertEqual(engine.sequence, 2)
        state = engine.state()
        state["stats"]["sequence"] = 999
        self.assertEqual(engine.state()["stats"]["sequence"], 2)

    def test_business_rejection_replays_after_state_changes(self):
        engine = ReferenceEngine()
        rejected = engine.handle("CANCEL\tr1\tfuture")
        self.assertEqual((rejected["code"], rejected["sequence"], rejected["recorded"]),
                         ("UNKNOWN_ORDER", 1, True))
        engine.handle("ADD\tr2\tfuture\tBUY\t100\t4\tGTC")
        retry = engine.handle("CANCEL\tr1\tfuture")
        self.assertEqual((retry["code"], retry["sequence"], retry["replayed"]), ("UNKNOWN_ORDER", 1, True))
        self.assertEqual(engine.handle("ORDER\tfuture")["order"]["remaining"], 4)

    def test_conflicting_request_never_advances_or_reserves_order(self):
        engine = ReferenceEngine()
        engine.handle("ADD\tr1\to1\tBUY\t100\t4\tGTC")
        conflict = engine.handle("ADD\tr1\to2\tSELL\t100\t3\tIOC")
        self.assertEqual((conflict["code"], conflict["recorded"], engine.sequence), ("REQUEST_CONFLICT", False, 1))
        accepted = engine.handle("ADD\tr2\to2\tSELL\t100\t3\tIOC")
        self.assertEqual(accepted["filled"], 3)

    def test_order_ids_stay_reserved_after_terminal_outcomes(self):
        engine = ReferenceEngine()
        engine.handle("ADD\tr1\to1\tBUY\t100\t4\tIOC")
        self.assertEqual(engine.handle("ORDER\to1")["code"], "ORDER_NOT_ACTIVE")
        result = engine.handle("ADD\tr2\to1\tBUY\t100\t2\tGTC")
        self.assertEqual((result["code"], result["sequence"], result["recorded"]), ("ORDER_ID_USED", 2, True))
        self.assertEqual(engine.handle("CANCEL\tr3\to1")["code"], "ORDER_NOT_ACTIVE")

    def test_active_limit_precedes_crossing_and_does_not_reserve_rejected_id(self):
        engine = ReferenceEngine(max_active=1)
        engine.handle("ADD\tr1\tmaker\tSELL\t100\t5\tGTC")
        rejected = engine.handle("ADD\tr2\ttaker\tBUY\t100\t5\tGTC")
        self.assertEqual((rejected["code"], rejected["trades"]), ("ACTIVE_LIMIT", []))
        ioc = engine.handle("ADD\tr3\ttaker\tBUY\t100\t5\tIOC")
        self.assertEqual((ioc["status"], ioc["filled"]), ("FILLED", 5))
        self.assertEqual(engine.handle("STATS")["seen_orders"], 2)

    def test_command_limit_keeps_reads_and_exact_retries(self):
        engine = ReferenceEngine(max_commands=1)
        original = engine.handle("ADD\tr1\to1\tBUY\t100\t4\tGTC")
        rejected = engine.handle("CANCEL\tr2\to1")
        self.assertEqual((rejected["code"], rejected["recorded"], rejected["sequence"]), ("COMMAND_LIMIT", False, 1))
        retry = engine.handle("ADD\tr1\to1\tBUY\t100\t4\tGTC")
        self.assertEqual(retry, {**original, "replayed": True})
        self.assertEqual(engine.handle("ADD\tr1\to1\tBUY\t101\t4\tGTC")["code"], "REQUEST_CONFLICT")
        self.assertEqual(engine.handle("STATS")["open_quantity"], 4)

    def test_state_and_depth_ordering_aggregate_price_levels(self):
        engine = ReferenceEngine()
        for command in ["ADD\tr1\tb1\tBUY\t90\t3\tGTC", "ADD\tr2\ta1\tSELL\t110\t2\tGTC",
                        "ADD\tr3\tb2\tBUY\t95\t4\tGTC", "ADD\tr4\tb3\tBUY\t95\t5\tGTC",
                        "ADD\tr5\ta2\tSELL\t105\t6\tGTC"]:
            engine.handle(command)
        self.assertEqual([o["order_id"] for o in engine.state()["orders"]], ["b2", "b3", "b1", "a2", "a1"])
        book = engine.handle("BOOK\t1")
        self.assertEqual(book["bids"], [{"price": 95, "quantity": 9, "orders": 2}])
        self.assertEqual(book["asks"], [{"price": 105, "quantity": 6, "orders": 1}])

    def test_protocol_rejects_ambiguous_or_out_of_bounds_inputs(self):
        engine = ReferenceEngine()
        bad = ["", "PING ", "PING\t", "PING\n", "STATS\r", "BOOK\t0", "BOOK\t01", "BOOK\t101",
               "CANCEL\tr\to\textra", "ORDER\tbad id", "ORDER\té", "ORDER\t" + "a" * 65,
               "ADD\tr\to\tBUY\t1.0\t1\tGTC", "ADD\tr\to\tBUY\t+1\t1\tGTC",
               "ADD\tr\to\tBUY\t1\t0\tGTC", "ADD\tr\to\tbuy\t1\t1\tGTC",
               "ADD\tr\to\tBUY\t1000000001\t1\tGTC", "ADD\tr\to\tBUY\t1\t1000001\tGTC",
               "ADD\tr\to\tBUY\t1\t1\tFOK", "X" * 1025, "\ud800"]
        for command in bad:
            with self.subTest(command=repr(command)):
                self.assertEqual(engine.handle(command), {"ok": False, "code": "INVALID_COMMAND", "sequence": 0})
        self.assertEqual(engine.handle("STATS")["recorded_requests"], 0)
        self.assertEqual(parse_command("ADD\tr\to\tBUY\t1000000000\t1000000\tGTC")[-3:], (1000000000, 1000000, "GTC"))

    def test_generator_is_reproducible_and_exercises_declared_categories(self):
        commands, metadata = generate_commands(seed=7, steps=300)
        self.assertEqual((commands, metadata), generate_commands(seed=7, steps=300))
        self.assertNotEqual(commands, generate_commands(seed=8, steps=300)[0])
        self.assertEqual(len(commands), 300)
        self.assertTrue({"exact_retry", "conflicting_retry", "invalid", "cancel", "read", "add"} <= metadata["categories"].keys())
        engine = ReferenceEngine()
        for command in commands:
            engine.handle(command)
            engine.check_invariants()
        self.assertGreater(engine.state()["stats"]["matched_quantity"], 0)
        self.assertLess(engine.sequence, len(commands))

    def test_differential_gate_preserves_json_types_and_rejects_duplicate_keys(self):
        # Python normally considers True == 1 and 1 == 1.0; a protocol
        # verification gate must reject either substitution for an integer.
        self.assertIsNotNone(first_difference({"sequence": 1}, {"sequence": True}))
        self.assertIsNotNone(first_difference({"sequence": 1}, {"sequence": 1.0}))
        self.assertIsNone(first_difference({"sequence": 1, "ok": True},
                                           strict_json('{"ok":true,"sequence":1}')))
        for text in ('{"ok":true,"ok":false}', '{"value":NaN}', '{"value":Infinity}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                strict_json(text)


if __name__ == "__main__":
    unittest.main()
