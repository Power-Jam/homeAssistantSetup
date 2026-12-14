"""
Single-channel LoRaWAN packet forwarder for an Adafruit RFM9x on a Raspberry Pi 5.
Speaks the Semtech UDP protocol to the network server (ChirpStack).

- Uplink:   scans the configured channels/SFs with CAD (Channel Activity Detection), receives the
            packet on whichever one is active and forwards it to TTN (PUSH_DATA).
- Downlink: polls TTN for replies (PULL_DATA), e.g. OTAA join-accepts, and transmits
            them at the exact timestamp TTN asks for (PULL_RESP -> TX_ACK).
- Filter:   only our own device(s) are forwarded (DEVEUIS). Join requests carry the DevEUI;
            data uplinks only carry the DevAddr, which is learned from the first data uplink
            after a join-accept we sent and kept in STATE_FILE across restarts.
- Legal limits: every downlink is checked against the 1 % duty cycle of its sub-band (rolling hour,
            kept in /data/airtime.json) and refused with DUTY_CYCLE_OVERFLOW if it would go over; the
            transmit power is capped at TX_POWER_MAX. Status for the dashboard: web/status.json.
- Efficiency: the radio's DIO0 pin (GPIO5) raises an interrupt on CadDone / RxDone / TxDone, so
            the process sleeps instead of busy-polling SPI. Falls back to polling if DIO0 is silent.
"""
import base64, collections, datetime, json, os, random, socket, time
import board, busio, spidev
from digitalio import DigitalInOut
import adafruit_rfm9x

# ---------- settings (from docker-compose environment) ----------
SERVER = os.getenv("TTN_SERVER", "eu1.cloud.thethings.network")
PORT = int(os.getenv("TTN_PORT", "1700"))
GW_EUI = bytes.fromhex(os.environ["GATEWAY_EUI"])
FREQS = [float(f) for f in os.getenv("FREQS", "868.3").split(",")]             # MHz
SFS = [int(s) for s in os.getenv("SFS", "7").split(",")]
TX_POWER_MAX = int(os.getenv("TX_POWER_MAX") or "10")     # dBm, radio output (antenna gain comes on top)
TX_OFFSET_US = int(os.getenv("TX_OFFSET_US", "0"))      # fine-tune downlink timing if needed
DEVEUIS = {e.strip().upper() for e in os.getenv("DEVEUIS", "").split(",") if e.strip()}  # empty = all
DIO0_GPIO = int(os.getenv("DIO0_GPIO", "5"))
STATE_FILE = os.getenv("STATE_FILE", "/app/state/devaddrs.json")
WEB_DIR = os.getenv("WEB_DIR", "/app/web")
# Share of the legal duty-cycle budget the gateway may use (0.9 = stay 10 % below the limit).
DUTY_CYCLE_USE = float(os.getenv("DUTY_CYCLE_USE", "0.9"))
AIRTIME_FILE = os.path.join(os.path.dirname(STATE_FILE), "airtime.json")

# ---------- legal limits: South Africa (ICASA Annexure B) = ERC Rec 70-03 / EN 300 220 ----------
# (from MHz, to MHz, duty cycle, max power in dBm EIRP). Duty cycle = share of any hour the
# transmitter may be on, per sub-band. 25 mW ERP = 14 dBm ERP ~ 16 dBm EIRP.
SUBBANDS = [
    (863.0, 865.0, 0.001, 16),
    (865.0, 868.0, 0.01, 16),
    (868.0, 868.6, 0.01, 16),     # 868.1 / 868.3 / 868.5: our channel, 36 s per hour
    (868.7, 869.2, 0.001, 16),
    (869.4, 869.65, 0.10, 29),    # 869.525 (classic RX2): 500 mW ERP, 360 s per hour
    (869.7, 870.0, 0.01, 16),
]

# ---------- SX127x registers ----------
REG_FIFO, REG_OPMODE = 0x00, 0x01
REG_FIFO_ADDR_PTR, REG_FIFO_TX_BASE, REG_FIFO_RX_CURRENT = 0x0D, 0x0E, 0x10
REG_IRQ_FLAGS, REG_RX_NB_BYTES, REG_PAYLOAD_LEN = 0x12, 0x13, 0x22
REG_INVERT_IQ, REG_INVERT_IQ2, REG_SYNC_WORD = 0x33, 0x3B, 0x39
REG_FRF_MSB, REG_MODEM_CONFIG2, REG_SYMB_TIMEOUT, REG_MODEM_CONFIG3 = 0x06, 0x1E, 0x1F, 0x26
REG_PKT_SNR, REG_PKT_RSSI, REG_RSSI, REG_MODEM_STAT = 0x19, 0x1A, 0x1B, 0x18
REG_DIO_MAPPING1 = 0x40
DIO0_RXDONE, DIO0_TXDONE, DIO0_CADDONE = 0x00, 0x40, 0x80
MODE_LORA_STDBY, MODE_LORA_TX, MODE_LORA_RX_CONT, MODE_LORA_CAD = 0x81, 0x83, 0x85, 0x87
IRQ_RX_DONE, IRQ_CRC_ERROR, IRQ_VALID_HEADER = 0x40, 0x20, 0x10
IRQ_TX_DONE, IRQ_CAD_DONE, IRQ_CAD_DETECTED = 0x08, 0x04, 0x01
RX_SYMB_TIMEOUT = 16          # after CAD hit: no valid header within 16+12 symbols -> false alarm

cs = DigitalInOut(board.CE1)
rfm = adafruit_rfm9x.RFM9x(
    busio.SPI(board.SCK, MOSI=board.MOSI, MISO=board.MISO),
    cs, DigitalInOut(board.D25), FREQS[0])

# Fast register access. Going through Blinka/bus_device costs ~0.3 ms per register
# (it reconfigures the bus every time). Same bus, same manually driven CS pin, no overhead.
fspi = spidev.SpiDev()
fspi.open(0, 0)
fspi.mode = 0
fspi.max_speed_hz = 8_000_000


def fr(reg):
    cs.value = False
    v = fspi.xfer2([reg & 0x7F, 0])[1]
    cs.value = True
    return v


def fr_buf(reg, n):
    cs.value = False
    v = fspi.xfer2([reg & 0x7F] + [0] * n)
    cs.value = True
    return bytes(v[1:])


def fw(reg, *vals):
    cs.value = False
    fspi.xfer2([reg | 0x80, *vals])
    cs.value = True


# ---------- DIO0 interrupt (kernel edge events, CLOCK_MONOTONIC timestamps) ----------
irq = None
try:
    import gpiod
    from gpiod.line import Direction, Edge
    irq = gpiod.request_lines("/dev/gpiochip0", consumer="rfm9x-dio0", config={
        DIO0_GPIO: gpiod.LineSettings(direction=Direction.INPUT, edge_detection=Edge.RISING)})
except Exception as e:                                       # noqa: BLE001 - polling still works
    print(f"DIO0 interrupt unavailable ({e}) - polling SPI", flush=True)


def arm(mapping):
    """Clear IRQ flags, route the wanted IRQ to DIO0 and drop stale edge events."""
    fw(REG_IRQ_FLAGS, 0xFF)
    fw(REG_DIO_MAPPING1, mapping)
    if irq:
        while irq.wait_edge_events(0):
            irq.read_edge_events()


def wait_irq(mask, timeout):
    """Wait until IRQ flag `mask` is set (DIO0 rises). Returns monotonic ns or None on timeout."""
    if irq:
        if irq.wait_edge_events(max(0.0, timeout)):
            return irq.read_edge_events()[-1].timestamp_ns
        return None
    end = time.monotonic() + timeout
    while not fr(REG_IRQ_FLAGS) & mask:
        if time.monotonic() > end:
            return None
    return time.monotonic_ns()


def hop(chan, freq, sf):
    """Precompute register values for one scan channel (frequency x SF)."""
    frf = int(freq * 1e6 * (1 << 19) / 32e6)
    return {"chan": chan, "freq": freq, "sf": sf, "sym_s": (1 << sf) / 125000,
            "frf": list(frf.to_bytes(3, "big")),
            "cfg2": (sf << 4) | 0x04,                        # SF, RX payload CRC on, timeout MSB 0
            "cfg3": 0x04 | (0x08 if sf >= 11 else 0)}        # AGC auto, low-data-rate opt SF11/12


# scan order: all frequencies at SF7 first, then SF8, ... (fastest SF checked most cheaply)
HOPS = [hop(FREQS.index(f), f, sf) for sf in SFS for f in FREQS]


def now_us():
    return (time.monotonic_ns() // 1000) & 0xFFFFFFFF


def utc():
    return datetime.datetime.now(datetime.timezone.utc)


# display time (log + viewer): South Africa, UTC+2 all year. Times sent to TTN stay UTC.
LOCAL_TZ = datetime.timezone(datetime.timedelta(hours=2), "SAST")


def local():
    return datetime.datetime.now(LOCAL_TZ)


def log(msg):
    print(f"{local():%H:%M:%S} {msg}", flush=True)


# ---------- device filter ----------
try:
    with open(STATE_FILE) as f:
        _st = json.load(f)
    devaddrs, learning = set(_st["devaddrs"]), bool(_st["learning"])
except (OSError, ValueError, KeyError, TypeError):
    devaddrs, learning = set(), False
devaddrs |= {a.strip().upper() for a in os.getenv("DEVADDRS", "").split(",") if a.strip()}


def save_state():
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump({"devaddrs": sorted(devaddrs), "learning": learning}, f)
    except OSError:
        pass


# ---------- duty cycle: rolling 1-hour airtime budget per sub-band ----------
def airtime_s(sf, size, bw=125000, preamble=8, crc=False, cr=1):
    """LoRa time on air (Semtech AN1200.13), explicit header. Downlinks have no payload CRC."""
    t_sym = (2 ** sf) / bw
    de = 1 if sf >= 11 else 0                                # LowDataRateOptimize
    n = 8 * size - 4 * sf + 28 + (16 if crc else 0)
    n_payload = 8 + max(-(-n // (4 * (sf - 2 * de))) * (cr + 4), 0)
    return (preamble + 4.25 + n_payload) * t_sym


def subband(freq):
    for i, (lo, hi, _, _) in enumerate(SUBBANDS):
        if lo <= freq <= hi:
            return i
    return None


def band_name(band):
    return f"{SUBBANDS[band][0]}-{SUBBANDS[band][1]} MHz"


def datr_sf(datr):
    return int(datr.split("SF")[1].split("BW")[0])


try:                                                         # survive restarts: the window is 1 h
    with open(AIRTIME_FILE) as f:
        tx_history = [tuple(e) for e in json.load(f)]        # (unix time, sub-band, seconds)
except (OSError, ValueError, TypeError):
    tx_history = []


def airtime_used(band, include_pending=True):
    """Seconds sent in `band` during the last hour (+ downlinks already scheduled)."""
    global tx_history
    cutoff = time.time() - 3600
    tx_history = [e for e in tx_history if e[0] > cutoff]
    used = sum(sec for _, b, sec in tx_history if b == band)
    if include_pending:
        for _, txpk in pending:
            if subband(float(txpk["freq"])) == band:
                used += airtime_s(datr_sf(txpk["datr"]), len(base64.b64decode(txpk["data"])))
    return used


def airtime_budget(band):
    return SUBBANDS[band][2] * 3600 * DUTY_CYCLE_USE


def record_tx(band, seconds):
    tx_history.append((time.time(), band, seconds))
    try:
        with open(AIRTIME_FILE, "w") as f:
            json.dump(tx_history, f)
    except OSError:
        pass


refused_total = capped_total = 0
last_power = None                 # (asked dBm, used dBm) of the last downlink


def write_status():
    """Airtime and power status for the dashboard (web/status.json)."""
    bands = sorted(({b for _, b, _ in tx_history} | {subband(f) for f in FREQS}) - {None})
    st = {
        "time": local().strftime("%Y-%m-%d %H:%M:%S SAST"),
        "tx_power_max": TX_POWER_MAX, "duty_cycle_use": DUTY_CYCLE_USE,
        "refused_total": refused_total, "capped_total": capped_total,
        "last_power": {"asked": last_power[0], "used": last_power[1]} if last_power else None,
        "bands": [{"name": band_name(b), "duty_cycle": SUBBANDS[b][2],
                   "used_s": round(airtime_used(b, False), 3),
                   "budget_s": round(airtime_budget(b), 1),
                   "legal_s": round(SUBBANDS[b][2] * 3600, 1),
                   "max_eirp_dbm": SUBBANDS[b][3]} for b in bands],
    }
    try:
        tmp = os.path.join(WEB_DIR, "status.json.tmp")
        with open(tmp, "w") as f:
            json.dump(st, f, separators=(",", ":"))
        os.replace(tmp, os.path.join(WEB_DIR, "status.json"))
    except OSError:
        pass


# ---------- packet log for the web viewer (web/packets.json, served by the "viewer" service) ----------
recent = collections.deque(maxlen=200)
MTYPES = ("JoinRequest", "JoinAccept", "UnconfDataUp", "UnconfDataDown",
          "ConfDataUp", "ConfDataDown", "RejoinRequest", "Proprietary")


def describe(pkt):
    """Readable LoRaWAN header. The application payload itself is encrypted (AppSKey);
    TTN decrypts it, so the temperature value is only visible in the TTN console/dashboard."""
    if not pkt:
        return {"type": "empty"}
    mtype = MTYPES[pkt[0] >> 5]
    d = {"type": mtype}
    if mtype == "JoinRequest" and len(pkt) == 23:
        d["deveui"] = pkt[9:17][::-1].hex().upper()
        d["devnonce"] = int.from_bytes(pkt[17:19], "little")
    elif "Data" in mtype and len(pkt) >= 12:
        d["devaddr"] = pkt[1:5][::-1].hex().upper()
        d["fcnt"] = int.from_bytes(pkt[6:8], "little")
        fopts = pkt[5] & 0x0F
        if len(pkt) > 12 + fopts:
            d["fport"] = pkt[8 + fopts]
    return d


def ours(d):
    """Is this uplink from one of our devices? After a join-accept we sent, the first data
    uplink with a known network's DevAddr is our device's new address:
    TTN (NetID 0x13 -> 0x26/0x27...) or ChirpStack default NetID 000000 (-> 0x00/0x01...)."""
    global learning
    if not DEVEUIS:
        return True
    if "deveui" in d:
        return d["deveui"] in DEVEUIS
    addr = d.get("devaddr")
    if addr is None:
        return False
    if addr in devaddrs:
        return True
    if learning and d["type"] in ("UnconfDataUp", "ConfDataUp") and addr[:2] in ("26", "27", "00", "01"):
        devaddrs.clear()                                     # a new join replaces the old address
        devaddrs.add(addr)
        learning = False
        save_state()
        log(f"learned DevAddr {addr} for {','.join(sorted(DEVEUIS))}")
        return True
    return False


def log_packet(**p):
    p["time"] = local().strftime("%Y-%m-%d %H:%M:%S SAST")
    recent.appendleft(p)
    try:
        tmp = os.path.join(WEB_DIR, "packets.json.tmp")
        with open(tmp, "w") as f:
            json.dump(list(recent), f, separators=(",", ":"))
        os.replace(tmp, os.path.join(WEB_DIR, "packets.json"))
    except OSError:
        pass                                                 # viewer is optional



def rx_mode():
    """Put the radio back into uplink-receive settings (BW125, CR4/5, CRC, sync 0x34, normal IQ)."""
    rfm.idle()
    rfm.spreading_factor = SFS[0]                            # also sets detection optimize regs
    rfm.signal_bandwidth = 125000
    rfm.coding_rate = 5
    rfm.enable_crc = True
    fw(REG_SYNC_WORD, 0x34)                                  # LoRaWAN public network
    # normal IQ: RX bit6 = 0, TX bit0 = 1 (SX1276: TX_OFF = 0x01)
    fw(REG_INVERT_IQ, (fr(REG_INVERT_IQ) & 0xBE) | 0x01)
    fw(REG_INVERT_IQ2, 0x1D)
    fw(REG_SYMB_TIMEOUT, RX_SYMB_TIMEOUT)
    fw(REG_OPMODE, MODE_LORA_STDBY)
    arm(DIO0_CADDONE)
    global cur_sf
    cur_sf = None


cur_sf = None
scan_cycles = hop_idx = 0
cad_hits = rx_timeouts = crc_errs = ignored = 0


def receive(h, deadline):
    """CAD saw activity on hop h: receive one packet in RX continuous.
    Returns (tmst, bytes) or None. No valid header within RX_SYMB_TIMEOUT + 12 symbols
    -> false alarm (noise or a neighbouring channel)."""
    global crc_errs, rx_timeouts
    t_hit = time.monotonic()
    arm(DIO0_RXDONE)
    fw(REG_OPMODE, MODE_LORA_RX_CONT)
    ts = wait_irq(IRQ_RX_DONE, (RX_SYMB_TIMEOUT + 12) * h["sym_s"])
    # no RxDone yet: keep going if a packet is under way (valid header, or the modem has
    # detected/synchronised on a preamble that started late in the window), else false alarm
    if ts is None and (fr(REG_IRQ_FLAGS) & IRQ_VALID_HEADER or fr(REG_MODEM_STAT) & 0x03):
        ts = wait_irq(IRQ_RX_DONE, deadline - time.monotonic())
    res = None
    if ts is not None:
        flags = fr(REG_IRQ_FLAGS)
        fw(REG_OPMODE, MODE_LORA_STDBY)
        if flags & IRQ_CRC_ERROR:
            crc_errs += 1
            log(f"{h['freq']} SF{h['sf']} CRC error")
            log_packet(dir="up", status="CRC error - not forwarded", freq=h["freq"],
                       sf=h["sf"], rssi=-157 + fr(REG_PKT_RSSI))
        elif flags & IRQ_RX_DONE:
            n = fr(REG_RX_NB_BYTES)
            fw(REG_FIFO_ADDR_PTR, fr(REG_FIFO_RX_CURRENT))
            res = ((ts // 1000) & 0xFFFFFFFF, fr_buf(REG_FIFO, n))
    else:
        rx_timeouts += 1
        rssi = -157 + fr(REG_RSSI)
        if rssi > -95:                                       # real signal, not noise: log it
            while -157 + fr(REG_RSSI) > -95 and time.monotonic() < deadline:
                time.sleep(0.001)
            log(f"CAD hit {h['freq']} SF{h['sf']} -> no header (modemstat "
                f"{fr(REG_MODEM_STAT):#04x}, rssi {rssi}, burst lasted "
                f"{(time.monotonic() - t_hit) * 1000:.0f} ms after CAD hit)")
            log_packet(dir="up", status="missed - caught mid-packet", freq=h["freq"],
                       sf=h["sf"], rssi=rssi)
    fw(REG_OPMODE, MODE_LORA_STDBY)
    arm(DIO0_CADDONE)
    return res


def radio_recover():
    """Radio stopped answering (reads 0xFF): exit so Docker restarts us with a full radio init."""
    log("RADIO NOT RESPONDING (check wiring/power) - restarting")
    time.sleep(5)
    raise SystemExit(1)


def scan(timeout, rx_deadline):
    """CAD-scan all hops for up to `timeout` s. Returns (tmst, bytes, hop) or None.
    A started reception is allowed to run until rx_deadline (next downlink)."""
    global cur_sf, scan_cycles, hop_idx, cad_hits
    end = time.monotonic() + timeout
    while True:
        h = HOPS[hop_idx]
        hop_idx = (hop_idx + 1) % len(HOPS)                  # resume here on the next call
        if hop_idx == 0:
            scan_cycles += 1
        if len(HOPS) > 1 or cur_sf is None:
            fw(REG_FRF_MSB, *h["frf"])                       # radio is in standby here
        if h["sf"] != cur_sf:
            fw(REG_MODEM_CONFIG2, h["cfg2"])
            fw(REG_MODEM_CONFIG3, h["cfg3"])
            cur_sf = h["sf"]
        fw(REG_OPMODE, MODE_LORA_CAD)
        wait_irq(IRQ_CAD_DONE, 0.2)
        flags = fr(REG_IRQ_FLAGS)
        if flags == 0xFF:                                    # radio not answering on SPI
            radio_recover()
        if not flags & IRQ_CAD_DONE:                         # should never happen
            fw(REG_OPMODE, MODE_LORA_STDBY)
        fw(REG_IRQ_FLAGS, 0xFF)
        if flags & IRQ_CAD_DETECTED:
            cad_hits += 1
            res = receive(h, rx_deadline)
            if res:
                return res[0], res[1], h
        if time.monotonic() >= end:
            return None


def tx_prepare(freq, sf, power, ipol, data):
    """Load a downlink into the radio so it can be fired instantly."""
    rfm.idle()
    rfm.frequency_mhz = freq
    rfm.spreading_factor = sf
    # LowDataRateOptimize must match the receiver: on for SF11/12 at BW125 (the SX1262 in the
    # SCB-5000 turns it on automatically). Without it SF12 downlinks (RX2) arrive corrupted.
    fw(REG_MODEM_CONFIG3, 0x04 | (0x08 if sf >= 11 else 0))  # AGC auto + LDRO for SF11/12
    rfm.signal_bandwidth = 125000
    rfm.coding_rate = 5
    rfm.enable_crc = False                                   # LoRaWAN downlinks have no payload CRC
    rfm.tx_power = max(5, min(power, TX_POWER_MAX))
    iq = fr(REG_INVERT_IQ) & 0xBE
    if ipol:                                                 # downlinks use inverted IQ
        fw(REG_INVERT_IQ, iq)                                # SX1276: TX inverted = bit0 CLEARED
        fw(REG_INVERT_IQ2, 0x19)
    else:
        fw(REG_INVERT_IQ, iq | 0x01)                         # TX normal = bit0 set
        fw(REG_INVERT_IQ2, 0x1D)
    fw(REG_FIFO_TX_BASE, 0x00)
    fw(REG_FIFO_ADDR_PTR, 0x00)
    fw(REG_FIFO, *data)
    fw(REG_PAYLOAD_LEN, len(data))
    arm(DIO0_TXDONE)


# ---------- Semtech UDP ----------
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.setblocking(False)
addr = (socket.gethostbyname(SERVER), PORT)
PUSH_DATA, PULL_DATA, PULL_RESP, TX_ACK = 0x00, 0x02, 0x03, 0x05
HDR_TAIL = GW_EUI


def send(ident, token=None, payload=None):
    msg = b"\x02" + (token or random.randbytes(2)) + bytes([ident]) + HDR_TAIL
    if payload is not None:
        msg += json.dumps(payload, separators=(",", ":")).encode()
    sock.sendto(msg, addr)


rx_ok = tx_ok = dl_in = 0
pending = []                      # list of (target_monotonic, txpk), sorted by target
last_stat = last_pull = 0.0


def handle_downlinks():
    global dl_in, refused_total
    while True:
        try:
            data = sock.recv(4096)
        except BlockingIOError:
            return
        if len(data) < 4 or data[3] != PULL_RESP:
            continue                                         # PUSH_ACK / PULL_ACK
        token = data[1:3]
        try:
            txpk = json.loads(data[4:])["txpk"]
        except (ValueError, KeyError):
            continue
        dl_in += 1
        freq, sf = float(txpk["freq"]), datr_sf(txpk["datr"])
        band = subband(freq)
        if band is None:                                     # not a legal sub-band
            send(TX_ACK, token, {"txpk_ack": {"error": "TX_FREQ"}})
            refused_total += 1
            log(f"downlink REFUSED: {freq} MHz is outside the allowed 863-870 MHz sub-bands")
            log_packet(dir="down", status="refused - frequency not allowed", freq=freq, sf=sf)
            write_status()
            continue
        need = airtime_s(sf, len(base64.b64decode(txpk["data"])))
        used, budget = airtime_used(band), airtime_budget(band)
        if used + need > budget:                             # would break the duty-cycle limit
            send(TX_ACK, token, {"txpk_ack": {"error": "DUTY_CYCLE_OVERFLOW"}})
            refused_total += 1
            log(f"downlink REFUSED (duty cycle): {used:.2f} s + {need:.3f} s > "
                f"{budget:.1f} s per hour in {band_name(band)}")
            log_packet(dir="down", status="refused - duty-cycle limit reached", freq=freq, sf=sf,
                       airtime_ms=round(need * 1000, 1), used_s=round(used, 2), budget_s=round(budget, 1))
            write_status()
            continue
        if txpk.get("imme"):
            target = time.monotonic()
        else:
            delta = (txpk["tmst"] - now_us() + TX_OFFSET_US) & 0xFFFFFFFF
            if delta > 0x7FFFFFFF:                           # timestamp already passed
                send(TX_ACK, token, {"txpk_ack": {"error": "TOO_LATE"}})
                log("downlink TOO LATE")
                log_packet(dir="down", status="TOO LATE - not sent", freq=txpk.get("freq"))
                continue
            target = time.monotonic() + delta / 1e6
        pending.append((target, txpk))
        pending.sort(key=lambda p: p[0])
        send(TX_ACK, token, {"txpk_ack": {"error": "NONE"}})
        log(f"downlink scheduled in {target - time.monotonic():.3f}s "
            f"@ {txpk['freq']} MHz {txpk['datr']}, asks {txpk.get('powe', '?')} dBm")


def transmit(target, txpk):
    global tx_ok, learning, capped_total, last_power
    sf = datr_sf(txpk["datr"])
    data = base64.b64decode(txpk["data"])
    freq = float(txpk["freq"])
    band = subband(freq)
    asked = int(txpk.get("powe", 14))
    power = max(5, min(asked, TX_POWER_MAX, SUBBANDS[band][3]))  # RFM9x PA_BOOST: 5..20 dBm
    if power < asked:
        capped_total += 1
    last_power = (asked, power)
    tx_prepare(freq, sf, power, txpk.get("ipol", True), data)
    if (t := target - time.monotonic() - 0.002) > 0:         # sleep, then spin the last 2 ms
        time.sleep(t)
    while time.monotonic() < target:
        pass
    late_ms = (time.monotonic() - target) * 1000
    fw(REG_OPMODE, MODE_LORA_TX)
    wait_irq(IRQ_TX_DONE, 3)
    tx_ok += 1
    air = airtime_s(sf, len(data))
    record_tx(band, air)
    used, budget = airtime_used(band, False), airtime_budget(band)
    log(f"TX {len(data)} bytes @ {txpk['freq']} MHz {txpk['datr']} {power} dBm"
        f"{f' (asked {asked}, capped)' if power < asked else ''} "
        f"(started {late_ms:.2f} ms after target, airtime {air * 1000:.0f} ms, "
        f"{used:.2f}/{budget:.1f} s this hour)")
    rx_mode()
    d = describe(data)
    if d["type"] == "JoinAccept":                            # next new DevAddr is our device's
        learning = True
        save_state()
    log_packet(dir="down", status=f"sent ({late_ms:.2f} ms after target)",
               freq=freq, sf=sf, size=len(data), raw=data.hex(), power=power, asked_power=asked,
               airtime_ms=round(air * 1000, 1), used_s=round(used, 2), budget_s=round(budget, 1), **d)
    write_status()


# ---------- start ----------
rx_mode()
if irq:                                                      # self-test: does DIO0 fire on CadDone?
    fw(REG_OPMODE, MODE_LORA_CAD)
    if not irq.wait_edge_events(0.05):
        print(f"DIO0 (GPIO{DIO0_GPIO}) did not fire - check wiring; polling SPI instead", flush=True)
        irq.release()
        irq = None
    fw(REG_OPMODE, MODE_LORA_STDBY)
    arm(DIO0_CADDONE)
print(f"Gateway {GW_EUI.hex().upper()} -> {SERVER}:{PORT} | scanning {FREQS} MHz x SF{SFS} BW125 "
      f"| downlinks ON, max {TX_POWER_MAX} dBm, {DUTY_CYCLE_USE:.0%} of the legal duty cycle "
      f"| {'DIO0 interrupt' if irq else 'SPI polling'} | devices "
      f"{','.join(sorted(DEVEUIS)) or 'ALL'} (DevAddr {','.join(sorted(devaddrs)) or '-'}{', learning' if learning else ''})",
      flush=True)
scan_start, scan_reported = time.monotonic(), False
write_status()

while True:
    now = time.monotonic()
    if now - last_stat > 30:
        send(PUSH_DATA, payload={"stat": {
            "time": utc().strftime("%Y-%m-%d %H:%M:%S GMT"),
            "rxnb": rx_ok + ignored, "rxok": rx_ok + ignored, "rxfw": rx_ok, "ackr": 100.0,
            "dwnb": dl_in, "txnb": tx_ok}})
        last_stat = now
        if not scan_reported and scan_cycles and now - scan_start > 20:
            log(f"scan cycle ~{(now - scan_start) * 1000 / scan_cycles:.1f} ms for {len(HOPS)} channels")
            scan_reported = True
        log(f"stat: cad_hits {cad_hits} rx_timeouts {rx_timeouts} crc_errs {crc_errs} "
            f"rx_ok {rx_ok} ignored {ignored} | downlink airtime "
            + ", ".join(f"{band_name(b['i'])}: {b['u']:.2f}/{airtime_budget(b['i']):.1f} s/h"
                        for b in [{"i": i, "u": airtime_used(i, False)}
                                  for i in sorted(({e[1] for e in tx_history} | {subband(FREQS[0])}) - {None})])
            + f" | power cap {TX_POWER_MAX} dBm")
        write_status()
    if now - last_pull > 5:                                  # keep downlink path open
        send(PULL_DATA)
        last_pull = now

    handle_downlinks()

    # transmit a scheduled downlink when it is (almost) due
    if pending and pending[0][0] - time.monotonic() < 0.03:
        target, txpk = pending.pop(0)
        if time.monotonic() - target > 0.01:
            log("downlink missed")
            log_packet(dir="down", status="missed - not sent", freq=txpk.get("freq"))
            continue
        transmit(target, txpk)
        continue

    window = 0.05
    rx_deadline = time.monotonic() + 4.0                     # longest EU868 uplink is < 3 s
    if pending:
        window = max(0.0, min(window, pending[0][0] - time.monotonic() - 0.03))
        rx_deadline = min(rx_deadline, pending[0][0] - 0.03)
    if window <= 0:
        continue
    res = scan(window, rx_deadline)
    if res is None:
        continue

    t_us, pkt, h = res
    rssi = -157 + fr(REG_PKT_RSSI)                           # HF port: RSSI = -157 + reg
    raw_snr = fr(REG_PKT_SNR)
    snr = (raw_snr - 256 if raw_snr > 127 else raw_snr) / 4.0
    d = describe(pkt)
    if not ours(d):
        ignored += 1
        log(f"ignored {d['type']} {d.get('deveui') or d.get('devaddr', '')} "
            f"@ {h['freq']} MHz SF{h['sf']} RSSI {rssi} (not our device)")
        continue
    rx_ok += 1
    send(PUSH_DATA, payload={"rxpk": [{
        "time": utc().isoformat().replace("+00:00", "Z"),
        "tmst": t_us, "chan": h["chan"], "rfch": 0, "freq": h["freq"], "stat": 1,
        "modu": "LORA", "datr": f"SF{h['sf']}BW125", "codr": "4/5",
        "rssi": rssi, "lsnr": snr, "size": len(pkt),
        "data": base64.b64encode(pkt).decode()}]})
    log(f"fwd {len(pkt)} bytes @ {h['freq']} MHz SF{h['sf']}  RSSI {rssi}  SNR {snr}")
    log_packet(dir="up", status="forwarded to ChirpStack", freq=h["freq"], sf=h["sf"], rssi=rssi,
               snr=snr, size=len(pkt), raw=pkt.hex(), **d)
