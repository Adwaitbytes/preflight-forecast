"""Preflight Forecast end to end on a real local subtensor chain (docs/LOCALNET_RUN.md).

    uv run python scripts/localnet_e2e.py               # about 35 minutes
    uv run python scripts/localnet_e2e.py --rounds 4    # fewer committed rounds
    uv run python scripts/localnet_e2e.py --validators 2 --lite
                                                        # two validators, separate stores,
                                                        # each on 200 blocks of source state;
                                                        # 20 committed rounds, about an hour
    uv run python scripts/localnet_e2e.py --validators 2 --lite --no-commit-reveal
                                                        # the same, weights in the clear

From a clean state to on-chain weights:

1. a fresh `subtensor-localnet:devnet` container (fast blocks) whose RPC node keeps
   archive state, because the validator reads commitments and times at past blocks;
2. a subnet created by a freshly generated owner key, hyperparameters per TESTNET.md
   with a short tempo, and `registry/localnet.json` rebuilt for this chain's genesis and
   measured block time, its SHA-256 committed by the owner hotkey;
3. one validator and five miners on fresh local-only keys: the honest model (`trend`),
   `persistence`, a lag copier, a lazy point guesser, and a replayer that resubmits the
   model's ciphertext from its own hotkey;
4. the real `neurons/miner.py` and `neurons/validator.py` processes: miners seal with
   drand quicknet and commit on chain; the validator snapshots at each cutoff, opens,
   resolves against the replayed mainnet panels, scores, and sets weights through the
   chain's commit-reveal;
5. the on-chain weights and incentives read back, and the container stopped.

`--validators 2` runs a second validator with its own key and store; the run then also
passes only if both stored the same score-table hash for every round they both scored.
`--lite` runs the validators on source snapshots (forecast/snapshots.py) with a 200-block
state window instead of reading the replay as an archive.

The keys are throwaway localnet keys under `.localnet/wallets` (gitignored), written
without a password; no mnemonic is ever printed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import bittensor as bt
from bittensor.signing import Signer
from bittensor.sp_core import Keypair

from forecast.admission import timelock_field
from forecast.drand import DrandTimelock
from forecast.host import BittensorHost, round_field, sha256_field
from forecast.registry import load_registry, parse_registry
from forecast.replay import ReplaySource
from forecast.sealing import commitment_info, drand_current_round
from forecast.sim.fakes import BlockClock
from forecast.sim.worlds import PanelSource
from forecast.store import Store
from forecast.validator import Validator, ValidatorConfig, format_table

ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / ".localnet"
WALLETS = RUN_DIR / "wallets"
LOGS = RUN_DIR / "logs"
TEMPLATE = ROOT / "registry" / "localnet.json"
PANELS = ROOT / "backtest" / "data"

CONTAINER = "forecast_localnet"
IMAGE = "ghcr.io/raofoundation/subtensor-localnet:devnet"
ENDPOINT = "ws://127.0.0.1:9944"
RPC = "http://127.0.0.1:9944"
# The image starts its nodes from /scripts/localnet.sh with the default 256-block state
# pruning, about 85 s at fast blocks. Node one, the one we query, is switched to archive.
ARCHIVE_PATCH = r"s|^    --rpc-port 9944$|    --rpc-port 9944\n    --state-pruning archive\n    --blocks-pruning archive|"

SUDO_URI = "//Alice"
RAO_PER_TAO = 1_000_000_000
LOCK_TAO = 10_000  # seeds the subnet pool; much less and registration fails on reserves
FUND_TAO = 100_000
VALIDATOR_STAKE_TAO = 1_000
TEMPO = 100
VERSION_KEY = 1
# The simulator's warm-up: genesis sits 12 mainnet days into the panels, half a 6-hour
# snapshot past the grid, so the localnet replays the same stretch the simulator scores.
WARMUP_BLOCKS = 12 * 7_200 + 900
# With --lite: B1's history in rounds, so the validators' warm-up (history plus one
# 12-round horizon) ends inside the run, and the rounds the miners commit by default, so
# several rounds are scored after it.
LITE_HISTORY_ROUNDS = 4
LITE_ROUNDS = 20
MINER_LEAD_BLOCKS = 240
TRANSIENT = ("nonce", "banned", "priority", "outdated", "stale", "future", "temporarily", "timeout", "connection")

MINERS: tuple[tuple[str, str], ...] = (
    ("model", "trend: the honest prune-risk model"),
    ("persistence", "sends the public baseline"),
    ("copier", "lag-copies the model's opened forecasts"),
    ("lazy", "today's value as every quantile, abstains on prunes"),
    ("replayer", "resubmits the model's ciphertext as its own"),
)


def say(line: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {line}", flush=True)


class E2EError(RuntimeError):
    pass


@dataclass(frozen=True)
class DevWallet:
    """Keys in memory; satisfies bittensor's KeyedWallet protocol."""

    coldkey: Signer
    hotkey: Signer

    @property
    def coldkeypub(self) -> Signer:
        return self.coldkey

    @property
    def hotkey_ss58(self) -> str:
        return self.hotkey.ss58_address

    @property
    def coldkey_ss58(self) -> str:
        return self.coldkey.ss58_address


def disk_wallet(name: str) -> DevWallet:
    """A fresh password-less wallet under .localnet/wallets, so the neuron processes load
    the same keys with --wallet-path. `suppress` keeps the SDK from printing mnemonics."""
    wallet = bt.Wallet(name=name, hotkey="default", path=str(WALLETS))
    wallet.regenerate_coldkey(mnemonic=Keypair.generate_mnemonic(), use_password=False, overwrite=True, suppress=True)
    wallet.regenerate_hotkey(mnemonic=Keypair.generate_mnemonic(), use_password=False, overwrite=True, suppress=True)
    return DevWallet(wallet.coldkey, wallet.hotkey)


def wait_until[T](read: Callable[[], T | None], what: str, timeout_s: float, every_s: float = 0.5) -> T:
    deadline = time.monotonic() + timeout_s
    while True:
        value = read()
        if value is not None and value is not False:
            return value
        if time.monotonic() > deadline:
            raise E2EError(f"timed out after {timeout_s:.0f} s waiting for {what}")
        time.sleep(every_s)


# --- container --------------------------------------------------------------------------


def docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if check and result.returncode != 0:
        raise E2EError(f"docker {args[0]} failed: {result.stderr.strip()}")
    return result


def rpc_head() -> int | None:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "chain_getHeader", "params": []}).encode()
    request = urllib.request.Request(RPC, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=2) as response:
            header: Any = json.loads(response.read())
    except (urllib.error.URLError, OSError, ValueError):
        return None
    number = (header.get("result") or {}).get("number")
    return int(number, 16) if isinstance(number, str) else None


def start_container() -> None:
    docker("rm", "-f", CONTAINER, check=False)
    script = (
        f"sed -i '{ARCHIVE_PATCH}' /scripts/localnet.sh"
        " && grep -q 'state-pruning archive' /scripts/localnet.sh"
        " && exec /scripts/localnet.sh True"
    )
    docker(
        "run", "-d", "--name", CONTAINER, "-p", "9944:9944", "-p", "9945:9945",
        "--entrypoint", "bash", IMAGE, "-c", script,
    )
    wait_until(lambda: (rpc_head() or 0) >= 2, "the localnet to produce blocks", 180)


def stop_container() -> None:
    docker("rm", "-f", CONTAINER, check=False)


# --- chain writes -----------------------------------------------------------------------


class Chain:
    def __init__(self) -> None:
        self.client = bt.Subtensor(ENDPOINT)
        self.sudo_wallet = DevWallet(Keypair.create_from_uri(SUDO_URI), Keypair.create_from_uri(SUDO_URI))

    @property
    def head(self) -> int:
        return int(self.client.block)

    def submit(self, what: str, send: Callable[[], Any]) -> Any:
        for attempt in range(8):
            try:
                result = send()
            except bt.BittensorError as error:
                message = str(error)
            else:
                if result.success:
                    return result
                message = str(result.message or result.error)
            if not any(marker in message.lower() for marker in TRANSIENT) or attempt == 7:
                raise E2EError(f"{what} failed: {message}")
            time.sleep(0.5 * (attempt + 1))
        raise E2EError(f"{what} failed")

    def call(self, what: str, call: Any, wallet: DevWallet, signer: str = "coldkey") -> Any:
        return self.submit(what, lambda: self.client.submit_call(call, wallet, signer=signer))

    def execute(self, what: str, intent: Any, wallet: DevWallet) -> Any:
        return self.submit(what, lambda: self.client.execute(intent, wallet))

    def sudo(self, what: str, call: Any) -> None:
        self.call(what, bt.calls.Sudo.sudo(call=self.client.compose(call)), self.sudo_wallet)

    def mint(self, address: str, tao: float) -> None:
        self.sudo("mint", bt.calls.Balances.force_set_balance(who=address, new_free=int(tao * RAO_PER_TAO)))

    def uid(self, netuid: int, hotkey: str) -> int | None:
        value = self.client.query(bt.storage.SubtensorModule.Uids, [netuid, hotkey])
        return None if value is None else int(value)

    def netuids(self) -> set[int]:
        return {int(info.netuid) for info in self.client.subnets.all()}

    def metagraph(self, netuid: int) -> Any:
        return self.client.subnets.metagraph(netuid, commitments=False)


def create_subnet(chain: Chain, owner: DevWallet) -> int:
    admin = bt.calls.AdminUtils
    # Global limits that otherwise throttle a throwaway chain; sudo is //Alice on devnet.
    chain.sudo("admin freeze window 0", admin.sudo_set_admin_freeze_window(window=0))
    chain.sudo("network rate limit 0", admin.sudo_set_network_rate_limit(rate_limit=0))
    chain.sudo("start call delay 0", admin.sudo_set_start_call_delay(delay=0))
    chain.sudo("lock reduction interval 1", admin.sudo_set_lock_reduction_interval(interval=1))
    chain.sudo("network lock cost", admin.sudo_set_network_min_lock_cost(lock_cost=LOCK_TAO * RAO_PER_TAO))
    before = chain.netuids()
    chain.execute("register subnet", bt.RegisterSubnet(hotkey_ss58=owner.hotkey_ss58), owner)
    created = wait_until(lambda: chain.netuids() - before or None, "the new netuid", 30)
    return max(created)


def configure(chain: Chain, netuid: int, commit_reveal: bool = True) -> None:
    """TESTNET.md section 4, by sudo instead of the rate-limited owner path, with a
    100-block tempo instead of 360. Without `commit_reveal`, weights are set in the clear:
    the chain reveals committed weights only once its drand worker has stored the reveal
    round, and on long runs api.drand.sh answers that worker with 429 until it falls behind."""
    admin = bt.calls.AdminUtils
    settings: list[tuple[str, Any]] = [
        (f"tempo {TEMPO}", admin.sudo_set_tempo(netuid=netuid, tempo=TEMPO)),
        (
            f"commit reveal {'on' if commit_reveal else 'off'}",
            admin.sudo_set_commit_reveal_weights_enabled(netuid=netuid, enabled=commit_reveal),
        ),
        ("commit reveal period 1", admin.sudo_set_commit_reveal_weights_interval(netuid=netuid, interval=1)),
        (f"weights version {VERSION_KEY}", admin.sudo_set_weights_version_key(netuid=netuid, weights_version_key=VERSION_KEY)),
        ("weights rate limit 0", admin.sudo_set_weights_set_rate_limit(netuid=netuid, weights_set_rate_limit=0)),
        ("collateral lock share 0", admin.sudo_set_collateral_lock_share(netuid=netuid, lock_share=0)),
        ("registrations per block", admin.sudo_set_max_registrations_per_block(netuid=netuid, max_registrations_per_block=64)),
        ("registrations per interval", admin.sudo_set_target_registrations_per_interval(netuid=netuid, target_registrations_per_interval=64)),
    ]
    for what, call in settings:
        chain.sudo(what, call)


def register(chain: Chain, netuid: int, wallet: DevWallet) -> int:
    # Signed here and submitted in the clear: since bittensor 11.3.x the SDK sends every
    # burned registration through the MEV shield, whose decrypted extrinsic never lands
    # on this localnet. register_limit caps the burn, as the shielded path would.
    call = bt.calls.SubtensorModule.register_limit(
        netuid=netuid, hotkey=wallet.hotkey_ss58, limit_price=1_000 * RAO_PER_TAO
    )

    def send() -> Any:
        unsigned = chain.client.prepare_call(call, address=wallet.coldkey_ss58)
        signature = bytes(wallet.coldkey.sign(bytes(unsigned.payload)))
        return chain.client.submit_signature(unsigned, signature)

    chain.submit("register", send)
    return wait_until(lambda: chain.uid(netuid, wallet.hotkey_ss58), "a UID", 30)


def measured_block_seconds(chain: Chain, span: int = 200) -> float:
    head = chain.head
    first = max(1, head - span)
    elapsed = chain.client.timestamp(head).timestamp() - chain.client.timestamp(first).timestamp()
    return round(elapsed / (head - first), 4)


def run_registry(genesis: int, block_seconds: float, history_rounds: int | None = None) -> tuple[Path, float]:
    """registry/localnet.json for this chain: its genesis and measured block time, with
    every horizon and the history kept at the same number of blocks. `history_rounds`
    shortens the history to that many rounds: a lite validator records its own history,
    and withholds B1 until it is complete, so a full template history would outlast the run."""
    template = load_registry(TEMPLATE).registry
    data = template.model_dump(mode="json")
    # Quantised so every horizon, a whole number of the shortest, is a whole number of
    # seconds and of blocks at once.
    shortest = min(template.horizon_blocks(spec) for spec in template.families)
    block_seconds = round(shortest * block_seconds) / shortest
    scale = block_seconds / template.block_seconds
    for family in data["families"]:
        family["horizon_s"] = round(family["horizon_s"] * scale)
    data.update(
        genesis_block=genesis,
        block_seconds=block_seconds,
        history_days=round(
            template.history_days * scale
            if history_rounds is None
            else history_rounds * template.delta_blocks * block_seconds / 86_400,
            9,
        ),
        name=f"{template.name} (genesis {genesis})",
    )
    raw = json.dumps(data, indent=2).encode()
    loaded = parse_registry(raw)
    for spec, original in zip(loaded.registry.families, template.families, strict=True):
        if loaded.registry.horizon_blocks(spec) != template.horizon_blocks(original):
            raise E2EError(f"{spec.id}: rescaling changed the horizon in blocks")
    path = RUN_DIR / "registry.json"
    path.write_bytes(raw)
    return path, block_seconds


# --- neurons ----------------------------------------------------------------------------


@dataclass
class Process:
    name: str
    popen: subprocess.Popen[bytes]
    log: Path


def launch(name: str, script: str, args: Sequence[str]) -> Process:
    log = LOGS / f"{name}.log"
    handle = log.open("wb")
    popen = subprocess.Popen(
        [sys.executable, str(ROOT / "neurons" / script), *args],
        cwd=RUN_DIR,
        stdout=handle,
        stderr=subprocess.STDOUT,
    )
    handle.close()
    return Process(name, popen, log)


def stop(processes: Sequence[Process]) -> None:
    for process in processes:
        if process.popen.poll() is None:
            process.popen.terminate()
    for process in processes:
        try:
            process.popen.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.popen.kill()


class Replayer(threading.Thread):
    """S6's attacker: each round, copy the model's fresh ciphertext and commit it from
    another hotkey before the cutoff. Its own connection, so it never shares a socket."""

    def __init__(self, netuid: int, target: str, wallet: DevWallet, delta: int, genesis: int) -> None:
        super().__init__(daemon=True)
        self.netuid = netuid
        self.target = target
        self.wallet = wallet
        self.delta = delta
        self.genesis = genesis
        self.halt = threading.Event()
        self.sent: list[tuple[int, int]] = []  # (round, head when sent)
        self.errors: list[str] = []

    def run(self) -> None:
        host = BittensorHost(bt.Subtensor(ENDPOINT))
        done: set[int] = set()
        while not self.halt.is_set():
            try:
                head = host.head()
                round_id = -(-(head - self.genesis) // self.delta) if head > self.genesis else 0
                open_block = self.genesis + (round_id - 1) * self.delta
                if round_id >= 1 and round_id not in done:
                    original = next((c for c in host.commitments(self.netuid, head) if c.hotkey == self.target), None)
                    parsed = timelock_field(original.fields) if original is not None else None
                    if original is not None and parsed is not None and original.block > open_block:
                        result = host.submit_commitment(self.netuid, commitment_info(*parsed), self.wallet)
                        if result.success:
                            done.add(round_id)
                            self.sent.append((round_id, head))
                        else:
                            self.errors.append(f"round {round_id}: {result.message}")
            except (bt.BittensorError, ConnectionError, OSError) as error:
                self.errors.append(str(error))
            self.halt.wait(1.0)


# --- reading the run back ---------------------------------------------------------------


def store_rows(path: Path, query: str, params: Sequence[Any] = ()) -> list[tuple[Any, ...]]:
    if not path.exists():
        return []
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        try:
            return list(db.execute(query, params))
        except sqlite3.OperationalError:
            return []


def chain_weights(chain: Chain, netuid: int, uid: int) -> list[tuple[int, int]]:
    rows: Any = chain.client.query(bt.storage.SubtensorModule.Weights, [netuid, uid])
    return [(int(a), int(b)) for a, b in rows or []]


@contextlib.contextmanager
def running_chain(keep: bool) -> Generator[None]:
    start_container()
    try:
        yield
    finally:
        if keep:
            say(f"container {CONTAINER} left running (--keep-container)")
        else:
            stop_container()
            say(f"container {CONTAINER} stopped and removed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rounds", type=int, default=None, help=f"rounds the miners commit (5, or {LITE_ROUNDS} with --lite)")
    parser.add_argument("--timeout-min", type=float, default=90.0)
    parser.add_argument("--keep-container", action="store_true", help="leave the chain up, for debugging")
    parser.add_argument("--validators", type=int, choices=(1, 2), default=1, help="validators to run")
    parser.add_argument("--lite", action="store_true", help="validators read only recent state, via snapshots")
    parser.add_argument(
        "--no-commit-reveal", action="store_true",
        help="set weights in the clear, for runs longer than the chain's drand worker keeps up with",
    )
    args = parser.parse_args()
    if args.rounds is None:
        args.rounds = LITE_ROUNDS if args.lite else 5
    if not (PANELS / "uid_panel.parquet").exists():
        raise E2EError(f"{PANELS} has no panels; run the backtest fetch first (backtest/README)")

    started = time.monotonic()
    shutil.rmtree(RUN_DIR, ignore_errors=True)
    LOGS.mkdir(parents=True)
    report: dict[str, Any] = {
        "rounds": args.rounds, "validators": args.validators, "lite": args.lite,
        "commit_reveal": not args.no_commit_reveal,
    }
    say("starting a fresh localnet container (archive state on the RPC node)")
    with running_chain(args.keep_container):
        report.update(run(args.rounds, args.timeout_min * 60, started, args.validators, args.lite, not args.no_commit_reveal))
    report["seconds"] = round(time.monotonic() - started, 1)
    (RUN_DIR / "report.json").write_text(json.dumps(report, indent=2, default=str))
    say(f"done in {report['seconds'] / 60:.1f} min; report in {RUN_DIR / 'report.json'}")
    return 0 if report.get("verdict") == "pass" else 1


def round_hashes(path: Path) -> dict[int, str]:
    return {int(r): str(h) for r, h in store_rows(path, "SELECT round_id, sha256 FROM round_scores")}


def run(
    rounds: int, timeout_s: float, started: float, validators: int = 1, lite: bool = False, commit_reveal: bool = True
) -> dict[str, Any]:
    chain = Chain()
    report: dict[str, Any] = {}
    spec = chain.client.query(("System", "LastRuntimeUpgrade"))
    report["runtime"] = str(spec)
    drand_first = chain.client.query(bt.storage.Drand.LastStoredRound)
    say(f"chain up at block {chain.head}; Drand.LastStoredRound {drand_first}, quicknet now {drand_current_round(time.time())}")
    report["drand_on_chain"] = {"last_stored_round": drand_first, "quicknet_now": drand_current_round(time.time())}

    say("generating local-only keys (never printed) and funding them")
    owner = disk_wallet("owner")
    validator = disk_wallet("validator")
    second = disk_wallet("validator2") if validators == 2 else None
    miners = {name: disk_wallet(name) for name, _ in MINERS}
    chain.mint(chain.sudo_wallet.coldkey_ss58, 10 * FUND_TAO)
    for wallet in (owner, validator, *([second] if second else []), *miners.values()):
        chain.mint(wallet.coldkey_ss58, FUND_TAO)

    netuid = create_subnet(chain, owner)
    say(f"owner {owner.coldkey_ss58[:10]}... created netuid {netuid}")
    configure(chain, netuid, commit_reveal)
    chain.execute("start call", bt.StartCall(netuid), owner)
    owner_uid = chain.uid(netuid, owner.hotkey_ss58)

    # Everyone registers before anyone stakes: staking first moves the pool and the
    # registrations then fail on reserves.
    uids = {"validator": register(chain, netuid, validator)}
    if second is not None:
        uids["validator2"] = register(chain, netuid, second)
    for name, wallet in miners.items():
        uids[name] = register(chain, netuid, wallet)
    for staker in (validator, *([second] if second else [])):
        chain.execute(
            "stake", bt.AddStake(staker.hotkey_ss58, netuid, VALIDATOR_STAKE_TAO, slippage_protection=False), staker
        )
    say(f"registered owner uid {owner_uid}, " + ", ".join(f"{k} uid {v}" for k, v in uids.items()))

    def permitted() -> bool:
        graph = chain.metagraph(netuid)
        wanted = {uids["validator"], uids.get("validator2", uids["validator"])}
        return wanted <= {int(n.uid) for n in graph.neurons if n.validator_permit}

    wait_until(permitted, "the validator's permit", 120, every_s=2)
    hyper = dict(chain.client.subnets.subnet_hyperparameters(netuid) or {})
    report["hyperparameters"] = {
        k: hyper.get(k)
        for k in ("tempo", "commit_reveal_weights_enabled", "commit_reveal_period", "weights_version",
                  "weights_rate_limit", "immunity_period", "max_validators", "activity_cutoff")
    }
    say(f"hyperparameters {report['hyperparameters']}")

    block_seconds = measured_block_seconds(chain)
    genesis = chain.head + 40
    registry_path, block_seconds = run_registry(genesis, block_seconds, LITE_HISTORY_ROUNDS if lite else None)
    loaded = load_registry(registry_path)
    registry = loaded.registry
    panel = PanelSource(PANELS, clock=BlockClock(0.0, block_seconds))
    origin = panel.range()[0] + WARMUP_BLOCKS - genesis
    say(
        f"measured {block_seconds} s per block; genesis {genesis}; DELTA {registry.delta_blocks} blocks;"
        f" host block h replays mainnet block {origin} + h; registry sha256 {loaded.hex}"
    )
    chain.call(
        "commit the registry hash",
        bt.calls.Commitments.set_commitment(netuid=netuid, info={"fields": [{"Sha256": "0x" + loaded.hex}]}),
        owner,
        signer="hotkey",
    )
    host = BittensorHost(chain.client)
    wait_until(lambda: host.registry_hash(netuid, host.finalized()) == loaded.hex, "the finalized registry hash", 60)

    common = [
        "--network", ENDPOINT, "--netuid", str(netuid), "--registry", str(registry_path),
        "--source", "replay", "--replay-origin", str(origin), "--replay-panels", str(PANELS),
        "--wallet-path", str(WALLETS), "--hotkey", "default", "--poll-seconds", "1",
    ]
    # The replay holds the whole panel, so without --lite it stands in for an archive.
    mode = ["--state-window", "200"] if lite else ["--no-snapshots"]
    validator_args = [*common, *mode, "--weights-interval", str(registry.delta_blocks)]
    processes = [
        launch("validator", "validator.py", [*validator_args, "--wallet", "validator",
                                             "--store", str(RUN_DIR / "validator.sqlite")]),
        launch("model", "miner.py", [*common, "--wallet", "model", "--strategy", "trend", "--lead-blocks", str(MINER_LEAD_BLOCKS)]),
        launch("persistence", "miner.py", [*common, "--wallet", "persistence", "--strategy", "persistence", "--lead-blocks", str(MINER_LEAD_BLOCKS)]),
        launch("copier", "miner.py", [*common, "--wallet", "copier", "--strategy", "lag-copy", "--copy-hotkey",
                                      miners["model"].hotkey_ss58, "--lead-blocks", str(MINER_LEAD_BLOCKS)]),
        launch("lazy", "miner.py", [*common, "--wallet", "lazy", "--strategy", "lazy", "--lead-blocks", str(MINER_LEAD_BLOCKS)]),
    ]
    if second is not None:
        processes.append(launch("validator2", "validator.py", [*validator_args, "--wallet", "validator2",
                                                               "--store", str(RUN_DIR / "validator2.sqlite")]))
    replayer = Replayer(netuid, miners["model"].hotkey_ss58, miners["replayer"], registry.delta_blocks, genesis)
    replayer.start()
    say(f"launched the validator, 4 miner processes and the replayer; logs in {LOGS}")

    schedule = registry.schedule
    last_cutoff = schedule.cutoff(rounds)
    store = RUN_DIR / "validator.sqlite"
    labels = {validator.hotkey_ss58: "validator", owner.hotkey_ss58: "owner"} | {w.hotkey_ss58: n for n, w in miners.items()}
    model_uid = uids["model"]
    deadline = started + timeout_s
    seen_cutoffs: dict[int, list[dict[str, Any]]] = {}
    miners_stopped = False
    last_note = ""
    try:
        while True:
            if time.monotonic() > deadline:
                raise E2EError("timed out before the model earned incentive")
            for process in processes:
                code = process.popen.poll()
                if code is not None and not (miners_stopped and not process.name.startswith("validator")):
                    raise E2EError(f"{process.name} exited with {code}; see {process.log}")
            head = chain.head
            for r in range(1, rounds + 1):
                cutoff = schedule.cutoff(r)
                if r not in seen_cutoffs and head > cutoff + 2:
                    seen_cutoffs[r] = [
                        {
                            "miner": labels.get(c.hotkey, c.hotkey[:10]),
                            "block": c.block,
                            "field": next(iter(c.fields[0])) if c.fields and isinstance(c.fields[0], dict) else "?",
                            "reveal_round": (timelock_field(c.fields) or (b"", None))[1],
                            "bytes": len((timelock_field(c.fields) or (b"", 0))[0]),
                            "in_window": schedule.open(r) < c.block <= cutoff,
                        }
                        for c in host.commitments(netuid, cutoff)
                    ]
                    say(f"round {r} cutoff {cutoff}: " + "; ".join(
                        f"{c['miner']}@{c['block']}{'' if c['in_window'] else ' (stale)'}"
                        for c in seen_cutoffs[r] if c["field"] == "TimelockEncrypted"
                    ))
            if not miners_stopped and head > last_cutoff + 5:
                replayer.halt.set()
                stop([p for p in processes if not p.name.startswith("validator")])
                miners_stopped = True
                say(f"round {rounds} closed at block {last_cutoff}: miners stopped; waiting for every horizon")
            pending = store_rows(store, "SELECT COUNT(*) FROM instances WHERE round_id <= ? AND resolved = 0", (rounds,))
            opened = store_rows(store, "SELECT opening, COUNT(*) FROM commitments WHERE opening IS NOT NULL GROUP BY opening")
            weights = store_rows(store, "SELECT block, weights FROM weights_log WHERE submitted = 1 ORDER BY block DESC LIMIT 1")
            graph = chain.metagraph(netuid)
            incentive = {int(n.uid): float(n.incentive) for n in graph.neurons}
            note = (
                f"head {head}; opened {dict(opened)}; unresolved {pending[0][0] if pending else '?'};"
                f" last weights {weights[0] if weights else None}; model incentive {incentive.get(model_uid, 0.0):.4f}"
            )
            if note != last_note:
                say(note)
                last_note = note
            if miners_stopped and pending and pending[0][0] == 0 and incentive.get(model_uid, 0.0) > 0.5:
                break
            time.sleep(5)
    finally:
        replayer.halt.set()
        stop(processes)

    say("reading the run back from the chain and the validator's store")
    head = chain.head
    graph = chain.metagraph(netuid)
    report.update(
        netuid=netuid,
        genesis=genesis,
        block_seconds=block_seconds,
        origin=origin,
        registry_sha256=loaded.hex,
        final_block=head,
        uids={name: uid for name, uid in uids.items()} | {"owner": owner_uid},
        commitments_at_cutoff=seen_cutoffs,
        replayer_sent=replayer.sent,
        replayer_errors=replayer.errors[:5],
    )
    report["metagraph"] = [
        {
            "uid": int(n.uid),
            "who": labels.get(str(n.hotkey), str(n.hotkey)[:10]),
            "incentive": round(float(n.incentive), 6),
            "emission": str(n.emission),
            "validator_permit": bool(n.validator_permit),
            "stake": str(n.total_stake),
        }
        for n in sorted(graph.neurons, key=lambda n: int(n.uid))
    ]
    report["onchain_weights"] = chain_weights(chain, netuid, uids["validator"])
    report["validator_weights_log"] = store_rows(store, "SELECT block, sha256, weights, submitted FROM weights_log ORDER BY block")
    report["admission"] = store_rows(store, "SELECT round_id, hotkey, block, admission, opening FROM commitments ORDER BY round_id, hotkey")
    report["admission"] = [(r, labels.get(h, h[:10]), b, a, o) for r, h, b, a, o in report["admission"]]
    revealed = chain.client.query_map(bt.storage.Commitments.RevealedCommitments, [netuid])
    report["chain_revealed_commitments"] = {labels.get(str(hk), str(hk)[:10]): len(v or []) for hk, v in revealed}
    report["drand_on_chain"]["last_stored_round_end"] = chain.client.query(bt.storage.Drand.LastStoredRound)
    validator_keys = {validator.hotkey_ss58} | ({second.hotkey_ss58} if second else set())
    labels |= {second.hotkey_ss58: "validator2"} if second else {}
    score_hashes = {
        labels.get(c.hotkey, c.hotkey[:10]): {"sha256": sha256_field(c.fields), "round": round_field(c.fields)}
        for c in host.commitments(netuid, head)
        if c.hotkey in validator_keys
    }
    report["validator_score_hash_on_chain"] = score_hashes

    rescore = Validator(
        ValidatorConfig(netuid=netuid, loaded=loaded, dry_run=True, commit_score_hash=False),
        host=host,
        source=ReplaySource(panel, host, origin=origin, block_seconds=block_seconds),
        timelock=DrandTimelock(),
        store=Store(store),
    )
    hidden = frozenset({uids["validator"], uids.get("validator2", uids["validator"])} | ({owner_uid} if owner_uid is not None else set()))
    table_block = int(report["validator_weights_log"][-1][0]) if report["validator_weights_log"] else host.finalized()
    report["score_table"] = format_table(rescore.score(table_block), labels, hide=hidden)
    for line in report["score_table"]:
        say(line)
    say(f"on-chain weights of validator uid {uids['validator']}: {report['onchain_weights']}")
    for row in report["metagraph"]:
        say(f"uid {row['uid']:>2} {row['who']:<12} incentive {row['incentive']:.6f} emission {row['emission']}")
    incentives: dict[int, float] = {int(n.uid): float(n.incentive) for n in graph.neurons}
    others = [incentives[uids[name]] for name in ("persistence", "copier", "lazy", "replayer")]
    model_incentive = incentives[model_uid]
    agree = True
    if second is not None:
        first_hashes, second_hashes = round_hashes(store), round_hashes(RUN_DIR / "validator2.sqlite")
        common_rounds = sorted(set(first_hashes) & set(second_hashes))
        report["round_hashes"] = {r: [first_hashes[r], second_hashes[r]] for r in common_rounds}
        agree = bool(common_rounds) and all(first_hashes[r] == second_hashes[r] for r in common_rounds)
        say(f"two validators, separate stores: {len(common_rounds)} rounds scored by both, identical hashes: {agree}")
    report["validators_agree"] = agree
    passed = model_incentive > 0.5 and all(x < 0.01 for x in others) and agree
    report["verdict"] = "pass" if passed else "fail"
    say(f"verdict: {report['verdict']} (model incentive {model_incentive:.4f}, others max {max(others):.4f})")
    return report


if __name__ == "__main__":
    raise SystemExit(main())
