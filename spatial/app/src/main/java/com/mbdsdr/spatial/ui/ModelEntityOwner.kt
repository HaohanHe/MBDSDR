package com.mbdsdr.spatial.ui

/**
 * Owns one asynchronously loaded ECS entity for the lifetime of a preview.
 *
 * Disposing before a load completes is safe: the late entity is destroyed instead
 * of being attached. Disposal is idempotent, so Compose teardown and explicit
 * preview cleanup cannot destroy the same entity twice.
 */
internal class ModelEntityOwner<T> {
    private var entity: T? = null
    var isDisposed = false
        private set

    fun attach(value: T, add: (T) -> Unit, destroy: (T) -> Unit) {
        if (isDisposed) {
            destroy(value)
            return
        }
        check(entity == null) { "Model entity already attached" }
        entity = value
        try {
            add(value)
        } catch (error: Throwable) {
            entity = null
            runCatching { destroy(value) }
            throw error
        }
    }

    fun dispose(destroy: (T) -> Unit) {
        if (isDisposed) return
        isDisposed = true
        val current = entity
        entity = null
        current?.let(destroy)
    }
}
