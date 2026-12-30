// Work Monitor calendar helper (ARCHITECTURE.md §3.7).
//
// Calendar data is TCC-protected, and TCC attributes access to the
// *responsible* process: a child of the Python agent would be judged as
// Python (no usage string -> denied). So this runs as its own LaunchAgent
// inside a tiny .app bundle whose Info.plist carries the purpose string.
//
// It only dumps upcoming events, as they are, to <state>/calendar.json; what
// counts as a "meeting" is decided by the agent (fat agent). Event-driven:
// rewrites on EKEventStoreChanged and every REFRESH_S (to slide the window),
// and only when the content actually changed (the agent stat()s the file).
import EventKit
import Foundation

let env = ProcessInfo.processInfo.environment
let stateDir = NSString(string: env["WM_STATE_DIR"] ?? "~/.local/state/work-monitor").expandingTildeInPath
let outURL = URL(fileURLWithPath: stateDir).appendingPathComponent("calendar.json")
let LOOK_BACK_S: TimeInterval = 12 * 3600  // meetings already in progress
let LOOK_AHEAD_S: TimeInterval = 36 * 3600
let REFRESH_S: TimeInterval = 15 * 60
let MAX_EVENTS = 40

var store = EKEventStore()
var lastBody = Data()
var pending: DispatchWorkItem?

func log(_ s: String) {
  let ts = ISO8601DateFormatter().string(from: Date())
  FileHandle.standardError.write("\(ts) \(s)\n".data(using: .utf8)!)
}

func access() -> String {
  switch EKEventStore.authorizationStatus(for: .event) {
  case .fullAccess: return "granted"
  case .writeOnly: return "write_only"
  case .denied: return "denied"
  case .restricted: return "restricted"
  case .notDetermined: return "not_determined"
  @unknown default: return "unknown"
  }
}

func myStatus(_ e: EKEvent) -> String {
  if let me = e.attendees?.first(where: { $0.isCurrentUser }) {
    switch me.participantStatus {
    case .accepted: return "accepted"
    case .declined: return "declined"
    case .tentative: return "tentative"
    case .pending: return "pending"
    default: return "unknown"
    }
  }
  return e.organizer?.isCurrentUser == true ? "organizer" : "none"
}

func calType(_ c: EKCalendar) -> String {
  switch c.type {
  case .local: return "local"
  case .calDAV: return "caldav"
  case .exchange: return "exchange"
  case .subscription: return "subscription"
  case .birthday: return "birthday"
  @unknown default: return "other"
  }
}

func dump() {
  let now = Date()
  var events: [[String: Any]] = []
  if access() == "granted" {
    let pred = store.predicateForEvents(withStart: now.addingTimeInterval(-LOOK_BACK_S),
                                        end: now.addingTimeInterval(LOOK_AHEAD_S), calendars: nil)
    let found = store.events(matching: pred)
      .filter { $0.endDate > now && $0.status != .canceled }
      .sorted { $0.startDate < $1.startDate }
    for e in found.prefix(MAX_EVENTS) {
      events.append([
        "title": e.title ?? "",
        "start": Int(e.startDate.timeIntervalSince1970),
        "end": Int(e.endDate.timeIntervalSince1970),
        "all_day": e.isAllDay,
        "calendar": e.calendar.title,
        "cal_type": calType(e.calendar),
        "status": myStatus(e),
        "attendees": e.attendees?.count ?? 0,
        "free": e.availability == .free,
      ])
    }
  }
  let doc: [String: Any] = ["access": access(), "events": events]
  guard let body = try? JSONSerialization.data(withJSONObject: doc, options: [.sortedKeys]) else { return }
  if body == lastBody { return }  // nothing new: don't wake the agent
  do {
    try FileManager.default.createDirectory(atPath: stateDir, withIntermediateDirectories: true)
    try body.write(to: outURL, options: .atomic)
    lastBody = body
    log("wrote \(events.count) events (access \(access()))")
  } catch {
    log("write failed: \(error.localizedDescription)")
  }
}

func dumpSoon() {  // EKEventStoreChanged comes in bursts while a sync lands
  pending?.cancel()
  let w = DispatchWorkItem { dump() }
  pending = w
  DispatchQueue.main.asyncAfter(deadline: .now() + 2, execute: w)
}

umask(0o077)  // meeting titles: owner-only
NotificationCenter.default.addObserver(forName: .EKEventStoreChanged, object: nil, queue: .main) { _ in
  dumpSoon()
}
Timer.scheduledTimer(withTimeInterval: REFRESH_S, repeats: true) { _ in dump() }

log("start: access \(access())")
if access() == "not_determined" {
  store.requestFullAccessToEvents { granted, err in
    DispatchQueue.main.async {
      if let err { log("access request: \(err.localizedDescription)") }
      log("access \(granted ? "granted" : "not granted")")
      store = EKEventStore()  // a store made before the grant may stay empty
      dump()
    }
  }
} else {
  dump()
}
RunLoop.main.run()
