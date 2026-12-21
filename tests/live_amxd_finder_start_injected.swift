import Foundation

@main
struct FinderStartInjectedTests {
    static func expectFailure(
        _ expected: FinderStartFailure,
        pid: Int32 = 733,
        bytes: Int = MemoryLayout<kinfo_proc>.size,
        status: Int32 = 0,
        errno: Int32 = 0,
        recordPID: Int32 = 733,
        seconds: Int64 = 1_797_765_217,
        microseconds: Int64 = 42
    ) {
        let query: (Int32, inout kinfo_proc) -> FinderProcessQuery = { _, info in
            info.kp_proc.p_pid = recordPID
            info.kp_proc.p_un.__p_starttime.tv_sec = time_t(seconds)
            info.kp_proc.p_un.__p_starttime.tv_usec = Int32(microseconds)
            return FinderProcessQuery(status: status, errno: errno, returnedBytes: bytes)
        }
        do {
            _ = try finderStartMicroseconds(
                pid: pid,
                query: query
            )
            fatalError("expected Finder process start failure \(expected)")
        } catch let failure as FinderStartFailure {
            assert(String(describing: failure) == String(describing: expected))
        } catch {
            fatalError("unexpected error \(error)")
        }
    }

    static func main() throws {
        let expectedBytes = MemoryLayout<kinfo_proc>.size
        let valid: (Int32, inout kinfo_proc) -> FinderProcessQuery = { _, info in
            info.kp_proc.p_pid = 733
            info.kp_proc.p_un.__p_starttime.tv_sec = 1_797_765_217
            info.kp_proc.p_un.__p_starttime.tv_usec = 0
            return FinderProcessQuery(status: 0, errno: 0, returnedBytes: expectedBytes)
        }
        do {
            let start = try readFinderProcessStart(733, query: valid)
            assert(start == 1_797_765_217_000_000)
        } catch { fatalError("valid exact Finder start refused: \(error)") }

        let lastMicrosecond: (Int32, inout kinfo_proc) -> FinderProcessQuery = { _, info in
            info.kp_proc.p_pid = 733
            info.kp_proc.p_un.__p_starttime.tv_sec = 1_797_765_217
            info.kp_proc.p_un.__p_starttime.tv_usec = 999_999
            return FinderProcessQuery(status: 0, errno: 0, returnedBytes: expectedBytes)
        }
        do {
            let start = try readFinderProcessStart(733, query: lastMicrosecond)
            assert(start == 1_797_765_217_999_999)
        } catch { fatalError("valid final microsecond refused: \(error)") }

        expectFailure(.sysctl(errno: 3), status: -1, errno: 3)
        expectFailure(.returnedSize(expected: expectedBytes, actual: 0), bytes: 0)
        expectFailure(.returnedSize(expected: expectedBytes, actual: expectedBytes - 1), bytes: expectedBytes - 1)
        expectFailure(.returnedSize(expected: expectedBytes, actual: expectedBytes + 1), bytes: expectedBytes + 1)
        expectFailure(.pidMismatch(expected: 733, actual: 734), recordPID: 734)
        expectFailure(.invalidSeconds(0), seconds: 0)
        expectFailure(.invalidSeconds(-1), seconds: -1)
        expectFailure(.invalidMicroseconds(-1), microseconds: -1)
        expectFailure(.invalidMicroseconds(1_000_000), microseconds: 1_000_000)
        expectFailure(.overflow, seconds: Int64.max)
        expectFailure(.overflow, seconds: Int64.max / 1_000_000, microseconds: 775_808)

        assert(
            guardReason(FinderStartFailure.sysctl(errno: 3))
                == "Finder KERN_PROC_PID sysctl failed (errno=3)"
        )
        assert(
            guardReason(FinderStartFailure.changedDuringObservation)
                == "Finder start identity changed during observation"
        )

        assert(finderProcessMIB(733) == [CTL_KERN, KERN_PROC, KERN_PROC_PID, 733])
        try requireSameFinderStart(1_797_765_217_000_042, 1_797_765_217_000_042)
        try requireApprovedFinderStart(
            source: "sysctl-kern-proc-pid-starttime-v1",
            prepared: 1_797_765_217_000_042,
            current: 1_797_765_217_000_042
        )
        do {
            try requireSameFinderStart(1_797_765_217_000_042, 1_797_765_217_000_043)
            fatalError("one-microsecond Finder drift was accepted")
        } catch FinderStartFailure.changedDuringObservation { }
        catch { fatalError("wrong Finder drift refusal: \(error)") }
        do {
            try requireApprovedFinderStart(
                source: "sysctl-kern-proc-pid-starttime-v1",
                prepared: 1_797_765_217_000_042,
                current: 1_797_765_217_000_043
            )
            fatalError("one-microsecond approved Finder drift was accepted")
        } catch FinderStartFailure.changedSinceApproval { }
        catch { fatalError("wrong approved Finder drift refusal: \(error)") }
        do {
            try requireApprovedFinderStart(source: nil, prepared: 1, current: 1)
            fatalError("missing Finder source tag was accepted")
        } catch FinderStartFailure.sourceMissingOrUnsupported { }
        catch { fatalError("wrong missing-source refusal: \(error)") }
        print("Finder start injected tests passed")
    }
}
