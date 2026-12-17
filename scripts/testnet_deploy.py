"""Preflight Forecast on the Bittensor testnet: deploy, run in the background, read back.

    uv run python scripts/testnet_deploy.py deploy    # subnet, keys, registrations, registry hash
    uv run python scripts/testnet_deploy.py redeploy --template registry/testnet_v2.json --out run/registry_v2.json
                                                      # a new registry and genesis, nothing re-registered
    uv run python scripts/testnet_deploy.py start     # validator and 4 miners under nohup
    uv run python scripts/testnet_deploy.py status    # chain and validator state now
    uv run python scripts/testnet_deploy.py stop      # stop the background neurons

Testnet only. Every connection checks the genesis hash against the testnet's before any
extrinsic, so a mistyped endpoint can never spend real TAO. Every step is idempotent and
remembered in `run/testnet_state.json` (gitignored), so a rerun continues where the last
one stopped instead of paying twice. The whole deployment is capped at BUDGET_TAO of the
funding coldkey's balance as first seen.

Keys: the funding wallet `preflight-validator` owns the subnet (hotkey `owner`) and
validates (hotkey `default`). Each miner gets its own fresh coldkey, so the engine never
pools them: `pf-honest`, `pf-persist`, `pf-copy`, `pf-lazy` under ~/.bittensor/wallets.
They are testnet-only throwaway keys written without a password; no mnemonic is printed.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import bittensor as bt
from bittensor.sp_core import Keypair

from forecast.host import BittensorHost
from forecast.registry import load_registry, parse_registry

ROOT = Path(__file__).resolve().parent.parent
RUN = ROOT / "run"
LOGS = RUN / "logs"
STATE = RUN / "testnet_state.json"
TEMPLATE = ROOT / "registry" / "testnet_demo.json"

ENDPOINT = "wss://test.finney.opentensor.ai:443"
TESTNET_GENESIS = "0x8f9cf856bf558a14440e75569c9e58594757048d7b3a84b5d25f6bd978263105"
FINNEY_GENESIS = "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"

FUNDER = "preflight-validator"
OWNER_HOTKEY = "owner"
VALIDATOR_HOTKEY = "default"
MINERS: dict[str, tuple[str, list[str]]] = {
    "honest": ("pf-honest", ["--strategy", "trend"]),
    "persistence": ("pf-persist", ["--strategy", "persistence"]),
    "copier": ("pf-copy", ["--strategy", "lag-copy"]),  # --copy-hotkey added at start
    "lazy": ("pf-lazy", ["--strategy", "lazy"]),
}
BUDGET_TAO = 2.5
MAX_LOCK_TAO = 1.5
MINER_FUND_TAO = 0.25
MAX_BURN_TAO = 0.2
VALIDATOR_STAKE_TAO = 0.1
GENESIS_LEAD = 30  # blocks between publishing the registry and round 0
MINER_LEAD_BLOCKS = 150  # 30 min before the cutoff: the first build reads days of archive history
RAO = 1_000_000_000


class DeployError(RuntimeError):
    pass


def say(line: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}", flush=True)


def connect() -> Any:
    """A testnet client, proven to be testnet by its genesis hash."""
    if ENDPOINT != "wss://test.finney.opentensor.ai:443":
        raise DeployError(f"refusing to run against {ENDPOINT}: testnet only")
    client = bt.Subtensor(ENDPOINT)
    genesis = str(client.query(("System", "BlockHash"), [0]))
    if genesis == FINNEY_GENESIS or genesis != TESTNET_GENESIS:
        raise DeployError(f"{ENDPOINT} answered with genesis {genesis}, not the testnet's; refusing")
    return client


def load_state() -> dict[str, Any]:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict[str, Any]) -> None:
    RUN.mkdir(exist_ok=True)
    temporary = STATE.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2))
    temporary.replace(STATE)


def wallet(name: str, hotkey: str = "default", *, create: bool = False) -> Any:
    """An existing wallet, or with `create` a fresh password-less one. Never overwrites a
    key file, and `suppress` keeps the SDK from printing mnemonics."""
    w = bt.Wallet(name=name, hotkey=hotkey)
    base = Path(w.path).expanduser() / name
    if create and not (base / "coldkey").exists():
        w.regenerate_coldkey(mnemonic=Keypair.generate_mnemonic(), use_password=False, overwrite=False, suppress=True)
    if create and not (base / "hotkeys" / hotkey).exists():
        w.regenerate_hotkey(mnemonic=Keypair.generate_mnemonic(), use_password=False, overwrite=False, suppress=True)
    if not (base / "coldkeypub.txt").exists() or not (base / "hotkeys" / hotkey).exists():
        raise DeployError(f"wallet {name}/{hotkey} is missing")
    return w


def free_tao(client: Any, address: str) -> float:
    account: Any = client.query(bt.storage.System.Account, [address])
    return int(account["data"]["free"]) / RAO


def wait_until[T](read: Callable[[], T | None], what: str, timeout_s: float, every_s: float = 6.0) -> T:
    deadline = time.monotonic() + timeout_s
    while True:
        value = read()
        if value is not None and value is not False:
            return value
        if time.monotonic() > deadline:
            raise DeployError(f"timed out waiting for {what}")
        time.sleep(every_s)


def ok(what: str, result: Any) -> Any:
    if not result.success:
        raise DeployError(f"{what} failed: {result.message or result.error}")
    say(f"{what}: ok")
    return result


class Budget:
    """Spend is measured, not estimated: the funder's balance against its first reading."""

    def __init__(self, client: Any, funder: str, state: dict[str, Any]) -> None:
        self.client = client
        self.funder = funder
        if "initial_tao" not in state:
            state["initial_tao"] = free_tao(client, funder)
            save_state(state)
        self.initial = float(state["initial_tao"])

    def spent(self) -> float:
        return self.initial - free_tao(self.client, self.funder)

    def allow(self, what: str, cost: float) -> None:
        spent = self.spent()
        if spent + cost > BUDGET_TAO:
            raise DeployError(f"{what} would take spend to {spent + cost:.4f} of the {BUDGET_TAO} tTAO budget")
        say(f"budget: spent {spent:.4f} tTAO so far; {what} costs about {cost:.4f}")


def burn_tao(client: Any, netuid: int) -> float:
    value: Any = client.query(bt.storage.SubtensorModule.Burn, [netuid])
    return int(getattr(value, "rao", value)) / RAO


def next_network_slot(client: Any) -> int:
    """The first block a new subnet registration can land in, network wide."""
    st = bt.storage.SubtensorModule
    limit = int(client.query(st.NetworkRateLimit))
    last = max(int(v) for _, v in client.query_map(st.NetworkRegisteredAt))
    return last + limit + 1


def register_subnet_when_free(client: Any, owner: Any, budget: Budget) -> float:
    """Slots are raced: another team took block 8,662,190, the first eligible one, while we
    waited for that block to arrive. So submit while the head is one block short of the
    slot, retry every block on a rate-limit refusal, and move on to the next slot if
    someone else takes this one. The lock cost jumps after each registration and decays,
    so it is checked at the slot, not hours before it. Returns the lock paid."""
    for _ in range(6):
        ready = next_network_slot(client)
        while (head := int(client.block)) < ready - 1:
            say(f"network registration rate limit: block {head}, next slot at {ready} (about {(ready - head) * 12 // 60} min)")
            time.sleep(min(300, max(3, (ready - 1 - head) * 12 - 6)))
        lock = float(client.subnets.subnet_registration_cost().tao)
        say(f"subnet lock cost at the slot {lock:.4f} tTAO")
        if lock > MAX_LOCK_TAO:
            say(f"the lock cost is over {MAX_LOCK_TAO}; skipping this slot")
            time.sleep(60)
            continue
        budget.allow("subnet creation", lock + 0.01)
        while next_network_slot(client) == ready and int(client.block) <= ready + 3:
            result = client.execute(bt.RegisterSubnet(hotkey_ss58=owner.hotkey.ss58_address), owner)
            if result.success:
                say(f"register subnet: ok near block {client.block}")
                return lock
            message = str(result.message or result.error)
            if "rate limit" not in message.lower():
                raise DeployError(f"register subnet failed: {message}")
            say(f"block {client.block}: slot not open yet, retrying")
            time.sleep(4)
        say("another registration took the slot; waiting for the next one")
    raise DeployError("could not win a subnet registration slot in 6 tries")


def uid_of(client: Any, netuid: int, hotkey: str) -> int | None:
    value = client.query(bt.storage.SubtensorModule.Uids, [netuid, hotkey])
    return None if value is None else int(value)


def deploy() -> None:
    client = connect()
    state = load_state()
    funder = wallet(FUNDER, VALIDATOR_HOTKEY)
    owner = wallet(FUNDER, OWNER_HOTKEY, create=True)
    budget = Budget(client, funder.coldkeypub.ss58_address, state)
    say(f"testnet head {client.block}; funder balance {free_tao(client, funder.coldkeypub.ss58_address):.4f} tTAO")

    # 1. The subnet.
    if "netuid" not in state:
        lock = register_subnet_when_free(client, owner, budget)
        owned = client.query_map(bt.storage.SubtensorModule.SubnetOwnerHotkey)
        mine = [int(n) for n, hk in owned if str(hk) == owner.hotkey.ss58_address]
        if not mine:
            raise DeployError("the new subnet is not visible yet; rerun deploy")
        state.update(netuid=max(mine), created_block=int(client.block), lock_tao=lock)
        save_state(state)
    netuid = int(state["netuid"])
    say(f"netuid {netuid}")

    if not state.get("started"):
        result = client.execute(bt.StartCall(netuid), owner)
        if not result.success and "already" not in str(result.message).lower():
            raise DeployError(f"start call failed: {result.message}")
        state["started"] = True
        save_state(state)
        say("start call: ok")

    # 2. Hyperparameters: TESTNET.md section 4 asks only for weights_version 1; the
    # testnet defaults already give commit-reveal on with period 1.
    hyper = dict(client.subnets.subnet_hyperparameters(netuid) or {})
    if int(hyper.get("weights_version") or 0) != 1:
        call = bt.calls.AdminUtils.sudo_set_weights_version_key(netuid=netuid, weights_version_key=1)
        result = client.submit_call(call, owner)
        say(f"weights_version 1: {'ok' if result.success else result.message}")

    def affordable_burn() -> float:
        """A new subnet opens at a burn near 1 tTAO that falls about 1% a block while nobody
        registers (measured on netuid 726), and each registration lifts it again. So wait
        for it to come under the cap rather than paying the opening price."""
        return wait_until(
            lambda: (b := burn_tao(client, netuid)) <= MAX_BURN_TAO and b,
            f"the burn on netuid {netuid} to fall under {MAX_BURN_TAO} tTAO", timeout_s=4 * 3600, every_s=60)

    burn = affordable_burn()
    say(f"registration burn on netuid {netuid}: {burn:.6f} tTAO")

    # 3. The validator.
    if uid_of(client, netuid, funder.hotkey.ss58_address) is None:
        budget.allow("validator registration", burn + 0.01)
        ok("register validator", client.execute(
            bt.BurnedRegister(netuid, funder.hotkey.ss58_address, max_burn_tao=MAX_BURN_TAO), funder))

    # 4. Miners, each with its own funded coldkey.
    for role, (name, _) in MINERS.items():
        miner = wallet(name, create=True)
        hotkey = miner.hotkey.ss58_address
        if uid_of(client, netuid, hotkey) is not None:
            continue
        burn = affordable_burn()
        balance = free_tao(client, miner.coldkeypub.ss58_address)
        need = min(MINER_FUND_TAO, burn + 0.03)
        if balance < need:
            top_up = round(need - balance, 6)
            budget.allow(f"funding {role}", top_up + 0.001)
            ok(f"fund {name} with {top_up} tTAO",
               client.execute(bt.Transfer(miner.coldkeypub.ss58_address, top_up, keep_alive=False), funder))
        burn_now = burn_tao(client, netuid)
        ok(f"register {role} ({name})", client.execute(
            bt.BurnedRegister(netuid, hotkey, max_burn_tao=min(MAX_BURN_TAO, burn_now * 1.5 + 1e-6)), miner))

    # 5. A validator permit, staking a little if the chain has not granted one.
    def permit() -> bool:
        graph = client.subnets.metagraph(netuid, commitments=False)
        return any(str(n.hotkey) == funder.hotkey.ss58_address and n.validator_permit for n in graph.neurons)

    if not permit() and not state.get("staked"):
        budget.allow("validator stake", VALIDATOR_STAKE_TAO + 0.01)
        ok("stake the validator", client.execute(
            bt.AddStake(funder.hotkey.ss58_address, netuid, VALIDATOR_STAKE_TAO, slippage_protection=False), funder))
        state["staked"] = True
        save_state(state)

    # 6. The registry: genesis a few blocks ahead, its hash committed by the owner hotkey.
    if "registry_sha256" not in state:
        publish_registry(client, owner, netuid, state, TEMPLATE, RUN / "registry.json", "demo")
    wait_for_registry(client, netuid, state)
    state["spent_tao"] = round(budget.spent(), 6)
    save_state(state)
    say(f"deploy done; spent {state['spent_tao']} tTAO of {BUDGET_TAO}")


def publish_registry(
    client: Any, owner: Any, netuid: int, state: dict[str, Any], template: Path, out: Path, label: str
) -> None:
    """Write `template` with a genesis GENESIS_LEAD blocks ahead to `out`, and commit its
    hash from the owner hotkey: the commitment fee is the only spend."""
    genesis = int(client.block) + GENESIS_LEAD
    data = load_registry(template).registry.model_dump(mode="json")
    data.update(genesis_block=genesis, name=f"preflight-forecast testnet {label} (netuid {netuid})")
    raw = json.dumps(data, indent=2).encode()
    loaded = parse_registry(raw)
    out.write_bytes(raw)
    ok("commit the registry hash", client.submit_call(
        bt.calls.Commitments.set_commitment(netuid=netuid, info={"fields": [{"Sha256": "0x" + loaded.hex}]}),
        owner, signer="hotkey"))
    state.update(genesis=genesis, registry_sha256=loaded.hex)
    save_state(state)


def wait_for_registry(client: Any, netuid: int, state: dict[str, Any]) -> None:
    host = BittensorHost(client)
    wait_until(lambda: host.registry_hash(netuid, host.finalized()) == state["registry_sha256"],
               "the finalized registry hash", 300)
    say(f"registry {state['registry_sha256']} on chain; genesis block {state['genesis']}")


def redeploy(template: Path, out: Path) -> None:
    """Move the running subnet to a new registry: a fresh genesis and its hash on chain.
    Nothing is registered again; the neurons pick it up when relaunched on `out`, with a
    fresh validator store (a store pins the registry hash it started with)."""
    client = connect()
    state = load_state()
    if "netuid" not in state:
        raise DeployError("run deploy first")
    netuid = int(state["netuid"])
    owner = wallet(FUNDER, OWNER_HOTKEY)
    funder = free_tao(client, wallet(FUNDER, VALIDATOR_HOTKEY).coldkeypub.ss58_address)
    say(f"testnet head {client.block}; funder balance {funder:.4f} tTAO")
    state.setdefault("previous_registries", []).append(
        {"genesis": state.get("genesis"), "registry_sha256": state.get("registry_sha256")})
    publish_registry(client, owner, netuid, state, template, out, template.stem.removeprefix("testnet_"))
    wait_for_registry(client, netuid, state)
    spent = funder - free_tao(client, wallet(FUNDER, VALIDATOR_HOTKEY).coldkeypub.ss58_address)
    say(f"redeploy done; the commitment cost {spent:.6f} tTAO")


def start() -> None:
    state = load_state()
    if "registry_sha256" not in state:
        raise DeployError("run deploy first")
    connect()
    LOGS.mkdir(parents=True, exist_ok=True)
    netuid = str(state["netuid"])
    common = ["--network", "test", "--source", "archive", "--netuid", netuid,
              "--registry", str(RUN / "registry.json"), "--poll-seconds", "12"]
    honest = wallet(MINERS["honest"][0]).hotkey.ss58_address
    jobs: dict[str, list[str]] = {
        "validator": ["validator.py", *common, "--wallet", FUNDER, "--hotkey", VALIDATOR_HOTKEY,
                      "--store", str(RUN / "validator.sqlite"), "--source-cache", str(RUN / "cache-validator.sqlite"),
                      "--weights-interval", "300"],
    }
    for role, (name, extra) in MINERS.items():
        args = [*extra, "--copy-hotkey", honest] if role == "copier" else extra
        jobs[role] = ["miner.py", *common, "--wallet", name, "--hotkey", "default", *args,
                      "--lead-blocks", str(MINER_LEAD_BLOCKS), "--source-cache", str(RUN / f"cache-{role}.sqlite")]
    pids: dict[str, int] = dict(state.get("pids", {}))
    for role, (script, *args) in jobs.items():
        if role in pids and _alive(pids[role]):
            say(f"{role} already running (pid {pids[role]})")
            continue
        with (LOGS / f"{role}.log").open("ab") as log:
            process = subprocess.Popen(
                ["nohup", sys.executable, str(ROOT / "neurons" / script), *args],
                cwd=RUN, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
            )
        pids[role] = process.pid
        say(f"{role} started (pid {process.pid}); log {LOGS / f'{role}.log'}")
    state["pids"] = pids
    save_state(state)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def stop() -> None:
    state = load_state()
    for role, pid in state.get("pids", {}).items():
        if _alive(int(pid)):
            os.killpg(int(pid), signal.SIGTERM)
            say(f"stopped {role} (pid {pid})")
    state["pids"] = {}
    save_state(state)


def status() -> None:
    client = connect()
    state = load_state()
    netuid = int(state["netuid"])
    head = int(client.block)
    registry = load_registry(RUN / "registry.json").registry
    schedule = registry.schedule
    say(f"netuid {netuid}; head {head}; round {schedule.round_for_block(head)}; genesis {state['genesis']};"
        f" spent {state.get('initial_tao', 0) - free_tao(client, wallet(FUNDER).coldkeypub.ss58_address):.4f} tTAO")
    labels = {wallet(FUNDER, OWNER_HOTKEY).hotkey.ss58_address: "owner",
              wallet(FUNDER, VALIDATOR_HOTKEY).hotkey.ss58_address: "validator"}
    labels |= {wallet(name).hotkey.ss58_address: role for role, (name, _) in MINERS.items()}
    graph = client.subnets.metagraph(netuid, commitments=False)
    for n in sorted(graph.neurons, key=lambda n: int(n.uid)):
        say(f"uid {int(n.uid):>2} {labels.get(str(n.hotkey), str(n.hotkey)[:10]):<11} permit {bool(n.validator_permit)!s:<5}"
            f" stake {n.total_stake} incentive {float(n.incentive):.6f} emission {n.emission}")
    val_uid = uid_of(client, netuid, wallet(FUNDER, VALIDATOR_HOTKEY).hotkey.ss58_address)
    if val_uid is not None:
        weights: Any = client.query(bt.storage.SubtensorModule.Weights, [netuid, val_uid])
        say(f"on-chain weights of validator uid {val_uid}: {list(weights or [])}")
    for c in BittensorHost(client).commitments(netuid, head):
        field = next(iter(c.fields[0])) if c.fields and isinstance(c.fields[0], dict) else "?"
        say(f"commitment {labels.get(c.hotkey, c.hotkey[:10]):<11} block {c.block} {field}")
    for role, pid in state.get("pids", {}).items():
        say(f"{role}: {'running' if _alive(int(pid)) else 'NOT running'} (pid {pid})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["deploy", "redeploy", "start", "status", "stop"])
    parser.add_argument("--template", type=Path, default=TEMPLATE, help="redeploy: the registry to move to")
    parser.add_argument("--out", type=Path, default=RUN / "registry.json", help="redeploy: where its deployed copy goes")
    args = parser.parse_args()
    if args.command == "redeploy":
        redeploy(args.template, args.out)
    else:
        {"deploy": deploy, "start": start, "status": status, "stop": stop}[args.command]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
