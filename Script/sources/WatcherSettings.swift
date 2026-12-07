import Foundation

struct WatcherSettings: Codable {
    let watchedFolder: String
    let mountPoint: String?
}
