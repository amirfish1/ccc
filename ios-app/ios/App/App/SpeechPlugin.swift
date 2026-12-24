import AVFoundation
import Capacitor
import Speech

/// One dictation. Everything runs on the main queue, and each recording owns
/// its engine and request, so a late callback from an old recording can never
/// touch a new one.
final class SpeechRecording {
    private let engine = AVAudioEngine()
    private let recognizer: SFSpeechRecognizer
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var generation = 0
    private var restarts = 0
    private var finished = false
    // iOS may begin its transcript again after a pause; keep what came before.
    private var committed = ""
    private var current = ""

    var onText: ((String) -> Void)?
    var onEnd: (() -> Void)?

    init?(language: String) {
        guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: language)) else { return nil }
        self.recognizer = recognizer
    }

    func start() throws {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playAndRecord, mode: .default, options: [.defaultToSpeaker])
        try session.setActive(true, options: .notifyOthersOnDeactivation)
        let input = engine.inputNode
        let format = input.outputFormat(forBus: 0)
        // installTap raises an uncatchable exception on an empty format.
        guard format.sampleRate > 0, format.channelCount > 0 else {
            throw NSError(domain: "CCCSpeech", code: 1,
                          userInfo: [NSLocalizedDescriptionKey: "No microphone is available."])
        }
        listen()
        input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
            self?.request?.append(buffer)
        }
        engine.prepare()
        do { try engine.start() } catch { finish(); throw error }
    }

    func finish() {
        guard !finished else { return }
        finished = true
        generation += 1
        engine.inputNode.removeTap(onBus: 0)
        engine.stop()
        request?.endAudio()
        task?.cancel()
        request = nil
        task = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        onEnd?()
    }

    private func listen() {
        generation += 1
        let mine = generation
        let request = SFSpeechAudioBufferRecognitionRequest()
        request.shouldReportPartialResults = true
        self.request = request
        task = recognizer.recognitionTask(with: request) { [weak self] result, error in
            let text = result?.bestTranscription.formattedString
            let ended = error != nil || result?.isFinal == true
            DispatchQueue.main.async { self?.received(text, ended: ended, from: mine) }
        }
    }

    private func received(_ text: String?, ended: Bool, from source: Int) {
        guard !finished, source == generation else { return }
        if let text = text, !text.isEmpty {
            if SpeechRecording.startsOver(from: current, to: text) { commit() }
            current = text
            restarts = 0
            onText?(joined)
        }
        guard ended else { return }
        // Long recordings and silences end a task, not the dictation.
        commit()
        restarts += 1
        if restarts > 3 { finish() } else { listen() }
    }

    private var joined: String { committed.isEmpty ? current : committed + " " + current }

    private func commit() {
        guard !current.isEmpty else { return }
        committed = joined
        current = ""
    }

    static func startsOver(from old: String, to new: String) -> Bool {
        let before = old.lowercased().split(separator: " ")
        let after = new.lowercased().split(separator: " ")
        guard before.count >= 3, after.count * 2 <= before.count, let first = after.first else { return false }
        return first != before[0]
    }
}

/// Dictation for the page. Keeps the name and calls of the community plugin it
/// replaces, which crashed when a recording started as another was ending.
@objc(CCCSpeechPlugin)
final class CCCSpeechPlugin: CAPPlugin, CAPBridgedPlugin {
    let identifier = "CCCSpeechPlugin"
    let jsName = "SpeechRecognition"
    let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "available", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "start", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "stop", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "checkPermissions", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "requestPermissions", returnType: CAPPluginReturnPromise)
    ]
    private var recording: SpeechRecording?

    @objc func available(_ call: CAPPluginCall) {
        call.resolve(["available": SFSpeechRecognizer()?.isAvailable ?? false])
    }

    @objc func start(_ call: CAPPluginCall) {
        let language = call.getString("language") ?? "en-US"
        DispatchQueue.main.async {
            guard SFSpeechRecognizer.authorizationStatus() == .authorized,
                  AVAudioSession.sharedInstance().recordPermission == .granted else {
                call.reject("Microphone or speech permission is missing.")
                return
            }
            self.recording?.finish()
            guard let next = SpeechRecording(language: language) else {
                call.reject("Speech recognition does not support this language.")
                return
            }
            next.onText = { [weak self] text in
                self?.notifyListeners("partialResults", data: ["matches": [text]])
            }
            next.onEnd = { [weak self, weak next] in
                if self?.recording === next { self?.recording = nil }
                self?.notifyListeners("listeningState", data: ["status": "stopped"])
            }
            self.recording = next
            do {
                try next.start()
                call.resolve()
            } catch {
                self.recording = nil
                call.reject(error.localizedDescription)
            }
        }
    }

    @objc func stop(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            self.recording?.finish()
            call.resolve()
        }
    }

    @objc override func checkPermissions(_ call: CAPPluginCall) {
        call.resolve(permissions())
    }

    @objc override func requestPermissions(_ call: CAPPluginCall) {
        SFSpeechRecognizer.requestAuthorization { _ in
            AVAudioSession.sharedInstance().requestRecordPermission { _ in
                DispatchQueue.main.async { call.resolve(self.permissions()) }
            }
        }
    }

    private func permissions() -> [String: String] {
        let speech: String
        switch SFSpeechRecognizer.authorizationStatus() {
        case .authorized: speech = "granted"
        case .notDetermined: speech = "prompt"
        default: speech = "denied"
        }
        let microphone: String
        switch AVAudioSession.sharedInstance().recordPermission {
        case .granted: microphone = "granted"
        case .undetermined: microphone = "prompt"
        default: microphone = "denied"
        }
        return ["speechRecognition": speech, "microphone": microphone]
    }
}
