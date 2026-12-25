"""The guarantees that let you hand this program your keys."""
import ast
import base64
import inspect
import os
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

import arbtrade
from arbtrade.config import Config, load_config, load_secrets
from arbtrade.config import KalshiCredentials, PolymarketUSCredentials
from arbtrade.core.types import Venue
from arbtrade.venues import base, kalshi, paper, polymarket_us
from arbtrade.venues.kalshi import KalshiSigner, to_kalshi_side
from arbtrade.venues.polymarket_us import PolymarketUSSigner

from .helpers import inst

SRC = Path(arbtrade.__file__).parent
MONEY_MOVEMENT = ("deposit", "withdraw", "transfer", "redeem", "convert", "payout", "bank", "wire", "ach")


class NoMoneyMovement(unittest.TestCase):
    def test_no_gateway_has_a_money_movement_method(self):
        for mod in (base, kalshi, paper, polymarket_us):
            for _, cls in inspect.getmembers(mod, inspect.isclass):
                if issubclass(cls, base.ExecutionVenue):
                    names = [n.lower() for n in dir(cls)]
                    for word in MONEY_MOVEMENT:
                        self.assertFalse([n for n in names if word in n], f"{cls.__name__} has a {word} method")

    def test_no_request_path_in_the_code_moves_money(self):
        for path in SRC.rglob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/"):
                    low = node.value.lower()
                    for word in MONEY_MOVEMENT:
                        self.assertNotIn(word, low, f"{path.name}: request path {node.value!r}")


class Secrets(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def write(self, name, text, mode=0o600):
        p = self.dir / name
        p.write_text(text)
        os.chmod(p, mode)
        return p

    def test_refuses_a_secrets_file_others_can_read(self):
        p = self.write("secrets.toml", "[kalshi]\n", 0o644)
        with self.assertRaises(PermissionError):
            load_secrets(p, env={})

    def test_reads_keys_and_never_shows_them(self):
        seed = base64.b64encode(b"\x01" * 32).decode()
        p = self.write("secrets.toml", f'[polymarket_us]\nkey_id = "id-1"\nsecret_key = "{seed}"\n')
        s = load_secrets(p, env={})
        self.assertTrue(s.has(Venue.POLYMARKET_US))
        self.assertFalse(s.has(Venue.KALSHI))
        self.assertNotIn(seed, repr(s))

    def test_kalshi_key_path_is_relative_to_the_folder_and_must_be_private(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        self.write("kalshi.pem", pem.decode(), 0o644)
        p = self.write("secrets.toml", '[kalshi]\nkey_id = "k"\nprivate_key_path = "kalshi.pem"\n')
        with self.assertRaises(PermissionError):
            load_secrets(p, env={})
        os.chmod(self.dir / "kalshi.pem", 0o600)
        self.assertTrue(load_secrets(p, env={}).has(Venue.KALSHI))

    def test_environment_variables_win(self):
        p = self.write("secrets.toml", "")
        seed = base64.b64encode(b"\x02" * 32).decode()
        s = load_secrets(p, env={"ARB_POLYMARKET_US_KEY_ID": "e", "ARB_POLYMARKET_US_SECRET_KEY": seed})
        self.assertEqual(s.polymarket_us.key_id, "e")


class ConfigTest(unittest.TestCase):
    def test_defaults_are_paper_and_two_percent(self):
        cfg = load_config(Path(tempfile.mkdtemp()) / "missing.toml")
        self.assertEqual(cfg.mode, "paper")
        self.assertEqual(cfg.risk.max_risk_pct, D(2))

    def test_risk_above_two_percent_is_clamped(self):
        p = Path(tempfile.mkdtemp()) / "config.toml"
        p.write_text("[risk]\nmax_risk_pct = 5\n")
        cfg = load_config(p)
        self.assertEqual(cfg.risk.max_risk_pct, D(2))
        self.assertTrue(cfg.warnings)

    def test_live_needs_loss_limits_and_allow_lists(self):
        self.assertEqual(len(Config(mode="live").live_blockers()), 4)
        p = Path(tempfile.mkdtemp()) / "config.toml"
        p.write_text('[general]\nmode = "live"\n[risk.daily_loss_limit_usd]\nkalshi = 5\npolymarket_us = 5\n'
                     '[risk.allowed_markets]\nkalshi = ["KXNBAGAME-*"]\npolymarket_us = ["aec-nba-*"]\n')
        cfg = load_config(p)
        self.assertEqual(cfg.live_blockers(), [])
        self.assertEqual(cfg.risk.daily_loss_limit_usd[Venue.KALSHI], D(5))

    def test_the_shipped_template_parses(self):
        tpl = SRC / "templates" / "config.toml"
        cfg = load_config(tpl)
        self.assertEqual(cfg.warnings, [])
        self.assertEqual(cfg.mode, "paper")
        self.assertEqual(cfg.paper.bankroll[Venue.KALSHI], D(100))


class Signing(unittest.TestCase):
    def test_kalshi_rsa_pss_signature_verifies(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        h = KalshiSigner(KalshiCredentials("kid", pem)).sign("post", "/trade-api/v2/portfolio/events/orders?x=1", 1700)
        self.assertEqual(h["KALSHI-ACCESS-TIMESTAMP"], "1700")
        key.public_key().verify(base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]),
                                b"1700POST/trade-api/v2/portfolio/events/orders",     # no query string
                                padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
                                hashes.SHA256())

    def test_kalshi_ed25519_key_also_works(self):
        key = ed25519.Ed25519PrivateKey.generate()
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        h = KalshiSigner(KalshiCredentials("kid", pem)).sign("GET", "/trade-api/v2/portfolio/balance", 5)
        key.public_key().verify(base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]), b"5GET/trade-api/v2/portfolio/balance")

    def test_polymarket_us_signature_matches_the_official_sdk(self):
        try:
            from nacl.signing import SigningKey
        except ImportError:
            self.skipTest("pynacl not installed (pip install arbtrade[dev])")
        seed = bytes(range(32))
        secret = base64.b64encode(seed + b"\x00" * 32).decode()       # 64-byte form: seed first
        h = PolymarketUSSigner(PolymarketUSCredentials("pid", secret)).sign("POST", "/v1/orders", 42)
        expected = SigningKey(seed).sign(b"42POST/v1/orders").signature
        self.assertEqual(base64.b64decode(h["X-PM-Signature"]), expected)
        self.assertEqual(h["X-PM-Access-Key"], "pid")

    def test_kalshi_no_orders_are_sent_as_the_yes_book(self):
        # Buying NO at 40 is a YES "ask" at 60 on Kalshi's one book.
        from arbtrade.core.types import Side
        self.assertEqual(to_kalshi_side(inst("kalshi:M:no"), Side.BUY, D("0.40")), ("ask", D("0.60")))
        self.assertEqual(to_kalshi_side(inst("kalshi:M:yes"), Side.SELL, D("0.40")), ("ask", D("0.40")))
        self.assertEqual(to_kalshi_side(inst("kalshi:M:no"), Side.SELL, D("0.40")), ("bid", D("0.60")))


if __name__ == "__main__":
    unittest.main()
