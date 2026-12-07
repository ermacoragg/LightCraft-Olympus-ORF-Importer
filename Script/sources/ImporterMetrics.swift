import Foundation
import IOKit

struct HostSample {
    let cpu: Double?
    let gpu: Int?
    let gpuRenderer: Int?
    let gpuTiler: Int?
    let gpuSharedBytes: Int64?
    let memoryBytes: Int64?
    let compressedBytes: Int64?
    let wiredBytes: Int64?
    let pressure: String?
    let swapBytes: Int64?
    let swapTotal: Int64?
    let swapDelta: Int64?
    let diskFree: Int64?
}

struct ProcessSample {
    let cpu: Double?
    let residentBytes: Int64
}

final class ImporterMetrics {
    let memoryCapacity = Int64(clamping: ProcessInfo.processInfo.physicalMemory)
    let coreCount = ProcessInfo.processInfo.activeProcessorCount
    private let host = mach_host_self()
    private let gpuService = IOServiceGetMatchingService(kIOMainPortDefault,
                                                         IOServiceMatching("IOAccelerator"))
    private var previousCPUTicks: [UInt32]?
    private var initialSwap: Int64?
    private var previousProcesses: [pid_t: (cpuTime: UInt64, time: TimeInterval)] = [:]

    deinit {
        if gpuService != IO_OBJECT_NULL {
            IOObjectRelease(gpuService)
        }
        mach_port_deallocate(mach_task_self_, host)
    }

    func sample(diskURL: URL) -> HostSample {
        let cpu = cpuUsage()
        let gpu = gpuStatistics()
        let memory = memoryStatistics()
        let pressure: Int32? = sysctl("kern.memorystatus_vm_pressure_level", value: 0)
        let pressureName = pressure.flatMap { [1: "Normale", 2: "Elevata", 4: "Critica"][$0] }
        let swap = sysctl("vm.swapusage", value: xsw_usage())
        let swapUsed = swap.map { Int64(clamping: $0.xsu_used) }
        if initialSwap == nil {
            initialSwap = swapUsed
        }
        let swapDelta = swapUsed.flatMap { used in initialSwap.map { used - $0 } }
        let diskFree = try? diskURL.resourceValues(forKeys: [.volumeAvailableCapacityKey])
            .volumeAvailableCapacity.map(Int64.init)

        return HostSample(
            cpu: cpu,
            gpu: gpu["Device Utilization %"]?.intValue,
            gpuRenderer: gpu["Renderer Utilization %"]?.intValue,
            gpuTiler: gpu["Tiler Utilization %"]?.intValue,
            gpuSharedBytes: gpu["In use system memory"]?.int64Value,
            memoryBytes: memory?.used,
            compressedBytes: memory?.compressed,
            wiredBytes: memory?.wired,
            pressure: pressureName,
            swapBytes: swapUsed,
            swapTotal: swap.map { Int64(clamping: $0.xsu_total) },
            swapDelta: swapDelta,
            diskFree: diskFree
        )
    }

    func processes(_ pids: [pid_t]) -> [pid_t: ProcessSample] {
        let now = ProcessInfo.processInfo.systemUptime
        var results: [pid_t: ProcessSample] = [:]
        var current: [pid_t: (cpuTime: UInt64, time: TimeInterval)] = [:]
        for pid in Set(pids) {
            var info = rusage_info_v4()
            let status = withUnsafeMutablePointer(to: &info) { pointer in
                pointer.withMemoryRebound(to: rusage_info_t?.self, capacity: 1) {
                    proc_pid_rusage(pid, RUSAGE_INFO_V4, $0)
                }
            }
            guard status == 0 else { continue }
            let cpuTime = info.ri_user_time + info.ri_system_time
            let cpu = previousProcesses[pid].flatMap { sample -> Double? in
                guard cpuTime >= sample.cpuTime, now > sample.time else { return nil }
                return Double(cpuTime - sample.cpuTime) / 1e9 / (now - sample.time) * 100
            }
            current[pid] = (cpuTime, now)
            results[pid] = ProcessSample(cpu: cpu, residentBytes: Int64(clamping: info.ri_resident_size))
        }
        previousProcesses = current
        return results
    }

    private func cpuUsage() -> Double? {
        var info = host_cpu_load_info()
        var count = mach_msg_type_number_t(MemoryLayout<host_cpu_load_info>.size / MemoryLayout<integer_t>.size)
        let status = withUnsafeMutablePointer(to: &info) { pointer in
            pointer.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                host_statistics(host, HOST_CPU_LOAD_INFO, $0, &count)
            }
        }
        guard status == KERN_SUCCESS else { return nil }
        let ticks = [info.cpu_ticks.0, info.cpu_ticks.1, info.cpu_ticks.2, info.cpu_ticks.3]
        defer { previousCPUTicks = ticks }
        guard let previous = previousCPUTicks else { return nil }
        let difference = zip(ticks, previous).map { Int64($0.0 &- $0.1) }
        let sum = difference.reduce(0, +)
        guard sum > 0 else { return nil }
        return 100 * Double(sum - difference[Int(CPU_STATE_IDLE)]) / Double(sum)
    }

    private func memoryStatistics() -> (used: Int64, compressed: Int64, wired: Int64)? {
        var info = vm_statistics64()
        var count = mach_msg_type_number_t(MemoryLayout<vm_statistics64>.size / MemoryLayout<integer_t>.size)
        let status = withUnsafeMutablePointer(to: &info) { pointer in
            pointer.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                host_statistics64(host, HOST_VM_INFO64, $0, &count)
            }
        }
        guard status == KERN_SUCCESS else { return nil }
        let page = Int64(vm_kernel_page_size)
        let compressed = Int64(info.compressor_page_count) * page
        let wired = Int64(info.wire_count) * page
        let anonymous = max(0, Int64(info.internal_page_count) - Int64(info.purgeable_count)) * page
        return (anonymous + wired + compressed, compressed, wired)
    }

    private func gpuStatistics() -> [String: NSNumber] {
        guard gpuService != IO_OBJECT_NULL else { return [:] }
        return IORegistryEntryCreateCFProperty(
            gpuService, "PerformanceStatistics" as CFString, kCFAllocatorDefault, 0
        )?.takeRetainedValue() as? [String: NSNumber] ?? [:]
    }

    private func sysctl<T>(_ name: String, value: T) -> T? {
        var value = value
        var size = MemoryLayout<T>.size
        let result = withUnsafeMutableBytes(of: &value) { buffer in
            sysctlbyname(name, buffer.baseAddress, &size, nil, 0)
        }
        guard result == 0, size == MemoryLayout<T>.size else { return nil }
        return value
    }
}
