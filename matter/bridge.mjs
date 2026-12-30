/**
 * AeroDose Matter Bridge (Node.js + `@matter/main`)
 *
 * Bridges every AeroChip served by the AeroDose Flask backend (`GET /api/v1/matter/state`)
 * onto a local Matter fabric as a child endpoint beneath a single `AggregatorEndpoint`:
 *   - `BridgedDeviceBasicInformation` (0x0039): name, cylinder label, serial ID, reachable
 *   - `OnOff` (0x0006): STRICTLY toggles AeroChip telemetry `logging_enabled` (NOT a gas valve!)
 *
 * Note: Mainstream consumer controllers (Apple Home / Google Home) do not natively render
 * custom LPG mass clusters (`0xFFF1FC01`), so this bridge exposes live telemetry logs and
 * logging control via standard clusters while preserving the full vendor cluster schema
 * in `/api/v1/matter/state` for Home Assistant / custom Matter controllers.
 *
 * Usage:
 *   node bridge.mjs --dry-run            # Zero deps: inspect mapped Matter endpoints
 *   npm install && npm start             # Start real Matter bridge (commission via QR/code)
 *
 * Environment variables:
 *   AERODOSE_SERVER=http://127.0.0.1:5000
 *   AERODOSE_MATTER_TOKEN=<optional token matching server env>
 *   AERODOSE_MATTER_POLL_MS=5000
 */

const SERVER = (process.env.AERODOSE_SERVER || "http://127.0.0.1:5000").replace(/\/+$/, "");
const TOKEN = process.env.AERODOSE_MATTER_TOKEN || "";
const POLL_MS = Math.max(2000, Number(process.env.AERODOSE_MATTER_POLL_MS || "5000"));
const DRY_RUN = process.argv.includes("--dry-run");

function authHeaders(extra = {}) {
  const h = { ...extra };
  if (TOKEN) h["X-Matter-Token"] = TOKEN;
  return h;
}

async function fetchMatterState() {
  const resp = await fetch(`${SERVER}/api/v1/matter/state`, { headers: authHeaders() });
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status} from /api/v1/matter/state (set AERODOSE_MATTER_TOKEN if needed)`);
  }
  return resp.json();
}

async function pushLoggingToggle(aerochipId, enabled) {
  const resp = await fetch(
    `${SERVER}/api/v1/matter/endpoints/${encodeURIComponent(aerochipId)}/logging`,
    {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ logging_enabled: Boolean(enabled) }),
    }
  );
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status} toggling logging for ${aerochipId}`);
  }
  return resp.json();
}

function summarizeEndpoints(state) {
  console.log(`[MATTER] Bridge: ${state.bridge.node_label} (VID=${state.bridge.vendor_id}, PID=${state.bridge.product_id})`);
  console.log(`[MATTER] Note  : ${state.prototype_note}`);
  console.log(`[MATTER] Endpoints (${state.endpoint_count}):`);
  for (const ep of state.endpoints) {
    const basic = ep.clusters["0x0039"];
    const onoff = ep.clusters["0x0006"];
    const lpg = ep.clusters["0xFFF1FC01"];
    const mass = lpg.grossMassGrams != null ? `${(lpg.grossMassGrams / 1000).toFixed(2)} kg` : "—";
    const rem = lpg.estLpgGrams != null ? `${(lpg.estLpgGrams / 1000).toFixed(2)} kg` : "set tare";
    console.log(
      `  EP ${String(ep.endpoint_id).padStart(5)} | ${ep.aerochip_id.padEnd(12)} | ` +
      `logging=${onoff.onOff ? "ON " : "OFF"} | gross=${mass.padEnd(9)} | rem=${rem.padEnd(9)} | ` +
      `reachable=${basic.reachable} | sim=${lpg.isSimulated}`
    );
  }
}

async function runDryRun() {
  const state = await fetchMatterState();
  summarizeEndpoints(state);
  console.log("[MATTER] Dry run complete. Run `npm install && npm start` to launch the live Matter fabric bridge.");
}

async function runBridge() {
  // Dynamically import @matter/main so --dry-run works with zero dependencies
  const matterMain = await import("@matter/main");
  const { OnOffPlugInUnitDevice } = await import("@matter/main/devices/on-off-plug-in-unit");
  const { BridgedDeviceBasicInformationServer } = await import(
    "@matter/main/behaviors/bridged-device-basic-information"
  );
  const { OnOffServer } = await import("@matter/main/behaviors/on-off");

  const { ServerNode, AggregatorEndpoint, Endpoint, VendorId } = matterMain;

  const initial = await fetchMatterState();
  summarizeEndpoints(initial);

  const serverNode = await ServerNode.create({
    id: "aerodose-matter-bridge",
    network: {
      port: initial.bridge.port || 5540,
    },
    commissioning: {
      passcode: initial.bridge.passcode,
      discriminator: initial.bridge.discriminator,
    },
    productDescription: {
      name: initial.bridge.product_name,
      deviceType: AggregatorEndpoint.deviceType,
    },
    basicInformation: {
      vendorName: "AeroDose (Prototype)",
      vendorId: VendorId(Number(initial.bridge.vendor_id)),
      nodeLabel: initial.bridge.node_label,
      productName: initial.bridge.product_name,
      productLabel: "AeroDose LPG Bridge",
      productId: Number(initial.bridge.product_id),
      serialNumber: "AERODOSE-BRIDGE-001",
      softwareVersion: 1,
      softwareVersionString: "0.4.0-simple",
    },
  });

  const aggregator = new Endpoint(AggregatorEndpoint, { id: "aerodose-aggregator" });
  await serverNode.add(aggregator);

  /** @type {Map<string, any>} */
  const children = new Map();
  /** @type {Set<string>} */
  const suppressEcho = new Set();

  async function syncEndpoint(epSpec) {
    const cid = epSpec.aerochip_id;
    const basic = epSpec.clusters["0x0039"];
    const onoff = epSpec.clusters["0x0006"];
    const lpg = epSpec.clusters["0xFFF1FC01"];

    if (!children.has(cid)) {
      const child = new Endpoint(
        OnOffPlugInUnitDevice.with(BridgedDeviceBasicInformationServer),
        {
          id: `chip-${cid.replace(/[^A-Za-z0-9_-]/g, "_")}`,
          number: epSpec.endpoint_id,
          bridgedDeviceBasicInformation: {
            nodeLabel: `${basic.nodeLabel} (${lpg.status})`.slice(0, 32),
            productName: basic.productName,
            productLabel: basic.productLabel,
            serialNumber: basic.serialNumber,
            reachable: Boolean(basic.reachable),
          },
          onOff: {
            onOff: Boolean(onoff.onOff),
          },
        }
      );

      child.events.onOff.onOff$Changed.on(async (newVal) => {
        if (suppressEcho.has(cid)) {
          suppressEcho.delete(cid);
          return;
        }
        console.log(`[MATTER -> AERODOSE] ${cid} logging_enabled -> ${newVal}`);
        try {
          await pushLoggingToggle(cid, newVal);
        } catch (err) {
          console.error(`[MATTER] Failed pushing toggle for ${cid}:`, err.message);
        }
      });

      await aggregator.add(child);
      children.set(cid, child);
      console.log(`[MATTER] Added bridged endpoint EP ${epSpec.endpoint_id} for ${cid}`);
      return;
    }

    const existing = children.get(cid);
    const currentOnOff = existing.state.onOff.onOff;
    if (currentOnOff !== Boolean(onoff.onOff)) {
      suppressEcho.add(cid);
      await existing.set({ onOff: { onOff: Boolean(onoff.onOff) } });
    }
    await existing.set({
      bridgedDeviceBasicInformation: {
        nodeLabel: `${basic.nodeLabel} (${lpg.status})`.slice(0, 32),
        productLabel: basic.productLabel,
        reachable: Boolean(basic.reachable),
      },
    });
  }

  for (const epSpec of initial.endpoints) {
    await syncEndpoint(epSpec);
  }

  await serverNode.start();
  console.log("[MATTER] Bridge started! Scan the QR code / manual pairing code shown above.");

  const timer = setInterval(async () => {
    try {
      const latest = await fetchMatterState();
      for (const epSpec of latest.endpoints) {
        await syncEndpoint(epSpec);
      }
    } catch (err) {
      console.warn("[MATTER] Sync poll warning:", err.message);
    }
  }, POLL_MS);

  process.on("SIGINT", async () => {
    clearInterval(timer);
    await serverNode.close();
    process.exit(0);
  });
}

(DRY_RUN ? runDryRun() : runBridge()).catch((err) => {
  console.error("[MATTER] Fatal error:", err.message);
  process.exit(1);
});
