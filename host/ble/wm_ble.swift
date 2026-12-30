// Work Monitor Bluetooth LE bridge (docs/TRANSPORTS.md §2.3).
//
// Python can't reach CoreBluetooth with the stdlib, and Bluetooth is TCC-
// protected per *responsible* process (a child of the Python agent would be
// judged as Python), so this runs as its own LaunchAgent inside a tiny .app
// whose Info.plist carries the usage string — same trick as the calendar helper.
//
// It is a dumb byte pipe. The agent connects to <state>/ble.sock; the helper
// scans for the board's service, connects, subscribes to TX, and from then on
// copies bytes both ways (TX notifications -> socket, socket -> RX writes in
// MTU-sized pieces). Board gone -> socket closed; socket closed -> board
// released. No scanning while nobody is connected. Lines, auth, timeouts and
// the choice of link stay in the agent (fat agent).
import CoreBluetooth
import Foundation

let SVC = CBUUID(string: "dce30001-be63-4ca8-b3ef-969997b8a4a8")
let RX = CBUUID(string: "dce30002-be63-4ca8-b3ef-969997b8a4a8")  // host -> board, write
let TX = CBUUID(string: "dce30003-be63-4ca8-b3ef-969997b8a4a8")  // board -> host, notify
let FIND_S: Double = 6  // scan + connect + discovery; then the agent falls back to USB

let env = ProcessInfo.processInfo.environment
let stateDir = NSString(string: env["WM_STATE_DIR"] ?? "~/.local/state/work-monitor").expandingTildeInPath
let sockPath = (stateDir as NSString).appendingPathComponent("ble.sock")

func log(_ s: String) {
  let ts = ISO8601DateFormatter().string(from: Date())
  FileHandle.standardError.write("\(ts) \(s)\n".data(using: .utf8)!)
}

func authName() -> String {
  switch CBManager.authorization {
  case .allowedAlways: return "allowed"
  case .denied: return "denied"
  case .restricted: return "restricted"
  case .notDetermined: return "not_determined"
  @unknown default: return "unknown"
  }
}

final class Bridge: NSObject, CBCentralManagerDelegate, CBPeripheralDelegate {
  var central: CBCentralManager!
  var listenFd: Int32 = -1
  var acceptSrc: DispatchSourceRead?
  var client: Int32 = -1
  var clientSrc: DispatchSourceRead?
  var board: CBPeripheral?
  var rx: CBCharacteristic?
  var ready = false
  var outQ = Data()  // agent bytes not yet written to RX
  var giveUp: DispatchWorkItem?
  var t0 = Date()

  func start() {
    central = CBCentralManager(delegate: self, queue: .main,
                               options: [CBCentralManagerOptionShowPowerAlertKey: false])
    listen()
  }

  // ---------------------------------------------------------------- socket
  func listen() {
    try? FileManager.default.createDirectory(atPath: stateDir, withIntermediateDirectories: true)
    unlink(sockPath)
    listenFd = socket(AF_UNIX, SOCK_STREAM, 0)
    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let path = Array(sockPath.utf8)
    guard path.count < MemoryLayout.size(ofValue: addr.sun_path) else { fatalError("socket path too long") }
    withUnsafeMutableBytes(of: &addr.sun_path) { $0.copyBytes(from: path) }
    let rc = withUnsafePointer(to: &addr) {
      $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
        bind(listenFd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
      }
    }
    guard rc == 0, Darwin.listen(listenFd, 2) == 0 else { fatalError("bind/listen \(sockPath): errno \(errno)") }
    let src = DispatchSource.makeReadSource(fileDescriptor: listenFd, queue: .main)
    src.setEventHandler { [unowned self] in self.accept() }
    src.resume()
    acceptSrc = src
    log("listening on \(sockPath)")
  }

  func accept() {
    let fd = Darwin.accept(listenFd, nil, nil)
    if fd < 0 { return }
    var one: Int32 = 1
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, socklen_t(MemoryLayout<Int32>.size))
    if client >= 0 { drop("replaced by a new agent connection") }  // the agent reconnected
    client = fd
    let src = DispatchSource.makeReadSource(fileDescriptor: fd, queue: .main)
    src.setEventHandler { [unowned self] in self.fromAgent() }
    src.resume()
    clientSrc = src
    t0 = Date()
    find()
  }

  func fromAgent() {
    var buf = [UInt8](repeating: 0, count: 4096)
    let n = read(client, &buf, buf.count)
    if n <= 0 {
      drop("agent closed")
      return
    }
    outQ.append(contentsOf: buf[0..<n])
    pump()
  }

  func toAgent(_ d: Data) {
    guard client >= 0 else { return }
    let ok = d.withUnsafeBytes { raw -> Bool in
      var off = 0
      while off < raw.count {
        let w = write(client, raw.baseAddress! + off, raw.count - off)
        if w <= 0 { return false }
        off += w
      }
      return true
    }
    if !ok { drop("write to agent failed") }
  }

  // Ends the session: the agent sees EOF, the board is released.
  func drop(_ why: String) {
    giveUp?.cancel()
    giveUp = nil
    if central.isScanning { central.stopScan() }
    if let b = board { central.cancelPeripheralConnection(b) }
    board = nil
    rx = nil
    ready = false
    outQ.removeAll()
    if client >= 0 {
      clientSrc?.cancel()
      clientSrc = nil
      close(client)
      client = -1
      log("session closed: \(why)")
    }
  }

  // ------------------------------------------------------------------ BLE
  func find() {
    guard client >= 0, board == nil, central.state == .poweredOn else {
      if central.state != .poweredOn && central.state != .unknown && central.state != .resetting {
        drop("Bluetooth \(stateName()) (authorization \(authName()))")
      }
      return  // .unknown/.resetting: centralManagerDidUpdateState calls find() again
    }
    let w = DispatchWorkItem { [unowned self] in
      self.drop(String(format: "board not found in %.0f s", FIND_S))
    }
    giveUp = w
    DispatchQueue.main.asyncAfter(deadline: .now() + FIND_S, execute: w)
    // Already connected at the system level (e.g. a previous helper instance)?
    if let p = central.retrieveConnectedPeripherals(withServices: [SVC]).first {
      connect(p)
    } else {
      central.scanForPeripherals(withServices: [SVC], options: nil)
    }
  }

  func connect(_ p: CBPeripheral) {
    if central.isScanning { central.stopScan() }
    board = p
    p.delegate = self
    central.connect(p, options: nil)
  }

  func stateName() -> String {
    switch central.state {
    case .poweredOn: return "on"
    case .poweredOff: return "off"
    case .unauthorized: return "unauthorized"
    case .unsupported: return "unsupported"
    case .resetting: return "resetting"
    default: return "unknown"
    }
  }

  func centralManagerDidUpdateState(_ c: CBCentralManager) {
    log("bluetooth \(stateName()), authorization \(authName())")
    if c.state == .poweredOn {
      find()
    } else if client >= 0 {
      drop("Bluetooth \(stateName())")
    }
  }

  func centralManager(_ c: CBCentralManager, didDiscover p: CBPeripheral,
                      advertisementData ad: [String: Any], rssi: NSNumber) {
    guard board == nil, client >= 0 else { return }
    let name = (ad[CBAdvertisementDataLocalNameKey] as? String) ?? p.name ?? "?"
    log(String(format: "found %@ rssi %@ after %.1f s", name, rssi, Date().timeIntervalSince(t0)))
    connect(p)
  }

  func centralManager(_ c: CBCentralManager, didConnect p: CBPeripheral) {
    p.discoverServices([SVC])
  }

  func centralManager(_ c: CBCentralManager, didFailToConnect p: CBPeripheral, error: Error?) {
    drop("connect failed: \(error?.localizedDescription ?? "?")")
  }

  func centralManager(_ c: CBCentralManager, didDisconnectPeripheral p: CBPeripheral, error: Error?) {
    guard p == board else { return }
    board = nil  // already gone: don't cancel it again
    drop("board disconnected\(error.map { ": " + $0.localizedDescription } ?? "")")
  }

  func peripheral(_ p: CBPeripheral, didDiscoverServices error: Error?) {
    guard let s = p.services?.first(where: { $0.uuid == SVC }) else {
      drop("service missing: \(error?.localizedDescription ?? "not found")")
      return
    }
    p.discoverCharacteristics([RX, TX], for: s)
  }

  func peripheral(_ p: CBPeripheral, didDiscoverCharacteristicsFor s: CBService, error: Error?) {
    let cs = s.characteristics ?? []
    guard let r = cs.first(where: { $0.uuid == RX }), let t = cs.first(where: { $0.uuid == TX }) else {
      drop("characteristics missing")
      return
    }
    rx = r
    p.setNotifyValue(true, for: t)  // the board greets (hello) once this lands
  }

  func peripheral(_ p: CBPeripheral, didUpdateNotificationStateFor ch: CBCharacteristic, error: Error?) {
    guard ch.uuid == TX else { return }
    if let e = error {
      drop("subscribe failed: \(e.localizedDescription)")
      return
    }
    giveUp?.cancel()
    giveUp = nil
    ready = true
    log(String(format: "linked to %@ in %.1f s (write %d B)", p.name ?? "?",
               Date().timeIntervalSince(t0), p.maximumWriteValueLength(for: .withoutResponse)))
    pump()
  }

  func peripheral(_ p: CBPeripheral, didUpdateValueFor ch: CBCharacteristic, error: Error?) {
    if ch.uuid == TX, let v = ch.value { toAgent(v) }
  }

  func peripheralIsReady(toSendWriteWithoutResponse p: CBPeripheral) { pump() }

  // Agent bytes -> RX, as fast as CoreBluetooth's flow control allows.
  func pump() {
    guard ready, let p = board, let r = rx else { return }
    let max = p.maximumWriteValueLength(for: .withoutResponse)
    while !outQ.isEmpty && p.canSendWriteWithoutResponse {
      let n = min(max, outQ.count)
      p.writeValue(outQ.prefix(n), for: r, type: .withoutResponse)
      outQ.removeFirst(n)
    }
  }
}

signal(SIGPIPE, SIG_IGN)
umask(0o077)  // the socket: owner only
let bridge = Bridge()
log("start: authorization \(authName())")
bridge.start()
RunLoop.main.run()
