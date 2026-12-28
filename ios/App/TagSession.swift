import AlarmCore
import CoreNFC

/// iOS's sheet for holding a Tag to the iPhone. One read per session.
@MainActor final class TagSession: NSObject {
    enum Failure: Error {
        case notAvailable
        case cancelled
        /// Something was held to the iPhone that is no chip card.
        case otherKind
        case system(NFCReaderError)
    }

    private var session: NFCTagReaderSession?
    private var waiting: CheckedContinuation<TagIdentity, any Error>?

    static var isAvailable: Bool { NFCTagReaderSession.readingAvailable }

    func read() async throws -> TagIdentity {
        guard Self.isAvailable, waiting == nil else { throw Failure.notAvailable }
        let tags = NFCTagReaderSession.Configuration(
            pollingOption: .iso14443, iso7816SelectIdentifiers: [TagReader.application.map { String(format: "%02X", $0) }.joined()])
        let session = NFCTagReaderSession(configuration: tags, delegate: self, queue: .main)
        self.session = session
        session.alertMessage = String(localized: "Hold the Tag to the top of your iPhone, and keep it there.")
        return try await withCheckedThrowingContinuation {
            waiting = $0
            session.begin()
        }
    }

    private func end(_ result: Result<TagIdentity, any Error>, message: LocalizedStringResource? = nil) {
        guard let waiting else { return }
        self.waiting = nil
        if let message {
            session?.invalidate(errorMessage: String(localized: message))
        } else {
            session?.invalidate()
        }
        session = nil
        waiting.resume(with: result)
    }

    private func found(_ tags: [NFCTag]) async {
        guard let session, let tag = tags.first else { return }
        guard case .iso7816(let card) = tag else {
            return end(.failure(Failure.otherKind), message: "This is not a Tag.")
        }
        do {
            let connection = Connection(session: session, tag: tag, card: card)
            try await connection.open()
            end(.success(try await TagReader.read { try await connection.send($0) }))
        } catch let error as NFCReaderError {
            end(.failure(Failure.system(error)), message: "Hold the Tag still, and try again.")
        } catch {
            end(.failure(error), message: "The Tag could not be read.")
        }
    }
}

/// CoreNFC's objects are not marked as safe to share. Here one thing at a time is asked of them.
private struct Connection: @unchecked Sendable {
    let session: NFCTagReaderSession
    let tag: NFCTag
    let card: any NFCISO7816Tag

    func open() async throws { try await session.connect(to: tag) }

    func send(_ command: CardCommand) async throws -> CardAnswer {
        let (data, sw1, sw2) = try await card.sendCommand(apdu: NFCISO7816APDU(
            instructionClass: command.cla, instructionCode: command.ins, p1Parameter: command.p1, p2Parameter: command.p2,
            data: command.data, expectedResponseLength: command.expected ?? -1))
        return CardAnswer(data: data, status: UInt16(sw1) << 8 | UInt16(sw2))
    }
}

// The session was given the main queue.
extension TagSession: @preconcurrency NFCTagReaderSessionDelegate {
    func tagReaderSessionDidBecomeActive(_ session: NFCTagReaderSession) {}

    func tagReaderSession(_ session: NFCTagReaderSession, didInvalidateWithError error: any Error) {
        guard let error = error as? NFCReaderError else { return end(.failure(error)) }
        end(.failure(error.code == .readerSessionInvalidationErrorUserCanceled ? Failure.cancelled : Failure.system(error)))
    }

    func tagReaderSession(_ session: NFCTagReaderSession, didDetect tags: [NFCTag]) {
        Task { await found(tags) }
    }
}
