import Foundation

/// Run target resolution and the overlay glide together. The press waits for
/// both; the glide is not an extra serial wait after lookup.
enum ActOverlap {
    static func resolveWhileGliding<T>(
        resolve: () async throws -> T,
        glide: () async -> Void
    ) async throws -> T {
        async let gliding: Void = glide()
        let resolved = try await resolve()
        await gliding
        return resolved
    }
}
