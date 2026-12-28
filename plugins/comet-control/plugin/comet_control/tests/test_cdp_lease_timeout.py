"""A never-settling Chrome debugger call must not keep a lease FIFO forever."""
from pathlib import Path
import subprocess
import unittest


WORKER = Path(__file__).resolve().parents[1] / "extension" / "service_worker.js"


class DebuggerLeaseTimeoutTests(unittest.TestCase):
    def _run(self, scenario):
        source = WORKER.read_text()

        def section(start, end):
            return source[source.index(start):source.index(end, source.index(start))]

        # Exercise the production queue, dispatcher, ownership proof and reaper.
        # Stub only browser APIs and storage; run timers on a compressed clock.
        code = "\n".join([
            section("function enqueueSession(", "function enqueueViewportCapture"),
            section("function requireSessionLease(", "async function renewSessionLease("),
            section("async function closeSession(", "function isControllableUrl("),
            section("async function send(tabId,", "async function evaluate("),
            section("function withTimeout(", "// Serialize chrome.scripting"),
            section("function assertRequestLive(", "async function boundedWait("),
            section("function codedError(", "\n}",) + "\n}",
        ])
        harness = r'''
const assert = require("node:assert/strict");
const realSetTimeout = globalThis.setTimeout;
const setTimeout = (fn, ms) => realSetTimeout(fn, Math.min(ms, 10));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const forever = new Promise(() => {});
const sessionQueues = new Map(), sessionLeases = new Map(), activeRunStates = new Set();
const attachedTabs = new Set(), injectedTabs = new Set(), tabConsoleCdp = new Map(), tabNetworkCdp = new Map();
const windows = new Set([21,22]), tabs = new Map([[11,21],[12,22]]);
const removals = [], calls = [];
let lookupHung = false, command = "hang", lateResolve;
const chrome = {
  debugger: {
    sendCommand(target, method) {
      calls.push([target.tabId, method]);
      if (target.tabId === 12 || command === "ok") return Promise.resolve({value: 1});
      if (command === "denied") return Promise.reject(new Error("policy denied"));
      return new Promise(resolve => {lateResolve = resolve;});
    },
    detach: () => forever,
  },
  tabs: {
    get: async id => {if (lookupHung && id === 11) return forever; if (!tabs.has(id)) throw new Error("No tab with id"); return {id,windowId:tabs.get(id)};},
    remove: async id => {tabs.delete(id);},
  },
  windows: {
    get: async id => {if (!windows.has(id)) throw new Error("No window with id"); return {id};},
    remove: async id => {windows.delete(id); for (const [tab, win] of tabs) if (win === id) tabs.delete(tab);},
  },
};
const ensureAttached = async () => {};
const requireSessionStateReady = async () => {};
const requireSessionId = id => id;
const leaseForTab = id => Array.from(sessionLeases.values()).find(r => r.tabId === id);
const persistSessionLeases = async () => {};
const recordLeaseRemoval = async (record, reason, evidence) => removals.push({id:record.sessionId,reason,...evidence});
const applyAgentWindowLayout = async () => {};
const deferAgentWindowLayout = async () => {};
const cleanupParityTab = () => {}, forgetLeaseCapabilities = () => {};
const dismissParityDialog = async () => {throw Error("cosmetic cleanup unavailable");};
const sendContentScriptMessage = () => forever;
const record = {sessionId:"mine", leaseToken:"owner", tabId:11, windowId:21, lastSeen:Date.now()-1000, ttlMs:20};
const peer = {sessionId:"peer",leaseToken:"peer-owner",tabId:12,windowId:22,lastSeen:Date.now(),ttlMs:600000};
sessionLeases.set("mine",record); sessionLeases.set("peer",peer);
const state = {tabId:11,deadlineAt:Date.now()+60000,cancelled:false,leaseRecord:record};
activeRunStates.add(state);
const owner = {sessionId:"mine",leaseToken:"owner"};
''' + code + r'''
async function scenario() {
SCENARIO
}
Promise.race([scenario(), new Promise((_, reject) => {
  const t = realSetTimeout(() => reject(Error("FIFO remained blocked")), 500);
  t.unref();
})]).then(() => console.log("ok"), error => {console.error(error); process.exitCode=1;});
 // A pending promise alone does not keep node alive. Require the success marker.
'''
        result = subprocess.run(["node", "-e", harness.replace("SCENARIO", scenario)],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ok", result.stdout, "production FIFO never completed")

    def test_wheel_timeout_unblocks_closeout_and_preserves_peer(self):
        self._run(r'''
const run = enqueueSession("mine", () => send(11, "Input.dispatchMouseEvent", {type:"mouseWheel"}));
const closeout = enqueueSession("mine", () => closeSession("mine"));
await assert.rejects(run, e => e.code === "LEASE_CDP_TIMEOUT");
assert.equal(state.cancelled,true);
assert.equal(record.cdpCleanupRequired,true);
assert.throws(() => requireSessionLease(owner), e => e.code === "LEASE_CLEANUP_REQUIRED");
await assert.rejects(send(11, "Input.dispatchMouseEvent"), e => e.code === "LEASE_CLEANUP_REQUIRED");
assert.equal(calls.length,1,"do not replay an unknown-outcome command");
await closeout;
assert.equal(sessionLeases.has("mine"),false);
assert.equal(tabs.has(11),false); assert.equal(windows.has(21),false);
assert.equal(removals[0].verified_absent,true);
lateResolve({value:"late"});
assert.equal(sessionLeases.has("mine"),false);
assert.equal(tabs.has(12),true); assert.equal(windows.has(22),true);
assert.equal((await send(12,"Runtime.evaluate")).value,1);
''')

    def test_expiry_reap_and_failed_proof_retains_ownership(self):
        self._run(r'''
await assert.rejects(enqueueSession("mine", () => send(11,"Input.dispatchMouseEvent")), e => e.code === "LEASE_CDP_TIMEOUT");
lookupHung=true;
await assert.rejects(reapExpiredSessions(), e => e.code === "LEASE_TARGET_READ_FAILED");
assert.equal(sessionLeases.get("mine"),record); assert.equal(record.closing,false);
assert.equal(removals.length,0,"timeout is not absence evidence");
lookupHung=false;
const reaped=await reapExpiredSessions();
assert.equal(reaped.length,1); assert.equal(removals[0].verified_absent,true);
assert.equal(sessionLeases.has("mine"),false);
assert.equal(sessionLeases.get("peer"),peer);
''')

    def test_healthy_and_explicit_rejection_do_not_quarantine(self):
        self._run(r'''
command="ok";
assert.equal((await send(11,"Runtime.evaluate")).value,1);
command="denied";
await assert.rejects(send(11,"Input.dispatchMouseEvent"), /policy denied/);
assert.equal(state.cancelled,false);
assert.equal(requireSessionLease(owner),record);
assert.throws(() => requireSessionLease({...owner,leaseToken:"wrong"}), /Invalid browser lease token/);
''')


if __name__ == "__main__":
    unittest.main()
