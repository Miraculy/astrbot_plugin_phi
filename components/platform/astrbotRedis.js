import fs from 'node:fs'
import path from 'node:path'
import MemoryRedis from './memoryRedis.js'

/** @import {RedisExpireOptions, RedisZSetItem} from './types.js' */

/**
 * AstrBot 持久化 Redis 兼容层。
 * 继承 MemoryRedis 语义并定期原子落盘到 AstrBot 插件数据目录，确保重启后绑定缓存、排行榜等数据不丢失。
 */
export default class AstrBotRedis extends MemoryRedis {
    /**
     * @param {object} [options]
     * @param {string} [options.filePath]
     * @param {number} [options.flushDelayMs=250]
     * @param {{ warn?: (...args: unknown[]) => void }} [options.logger]
     */
    constructor(options = {}) {
        super()
        this.filePath = options.filePath ? path.resolve(options.filePath) : ''
        this.flushDelayMs = Number.isFinite(Number(options.flushDelayMs)) ? Math.max(0, Number(options.flushDelayMs)) : 250
        this.logger = options.logger || console
        /** @type {ReturnType<typeof setTimeout> | null} */
        this.flushTimer = null
        this.dirty = false
        this.loadFromDisk()
    }

    loadFromDisk() {
        if (!this.filePath || !fs.existsSync(this.filePath)) return
        try {
            const raw = fs.readFileSync(this.filePath, 'utf8')
            if (!raw.trim()) return
            const parsed = JSON.parse(raw)
            const nowMs = Date.now()
            if (Array.isArray(parsed?.store)) {
                for (const entry of parsed.store) {
                    if (!Array.isArray(entry) || entry.length < 2) continue
                    const [key, item] = entry
                    if (typeof key !== 'string' || !item || typeof item !== 'object') continue
                    if (item.expiresAt && Number(item.expiresAt) <= nowMs) continue
                    this.store.set(key, {
                        value: item.value,
                        expiresAt: item.expiresAt ? Number(item.expiresAt) : undefined,
                    })
                }
            }
            if (Array.isArray(parsed?.zsets)) {
                for (const entry of parsed.zsets) {
                    if (!Array.isArray(entry) || entry.length < 2) continue
                    const [key, members] = entry
                    if (typeof key !== 'string' || !Array.isArray(members)) continue
                    const map = new Map()
                    for (const pair of members) {
                        if (!Array.isArray(pair) || pair.length < 2) continue
                        const score = Number(pair[1])
                        if (Number.isFinite(score)) map.set(String(pair[0]), score)
                    }
                    if (map.size > 0) this.zsets.set(key, map)
                }
            }
        } catch (error) {
            this.logger?.warn?.('[phi-plugin][astrbot-redis] 加载持久化缓存失败，已备份损坏文件并重置', error)
            try {
                fs.renameSync(this.filePath, `${this.filePath}.corrupt.${Date.now()}`)
            } catch { /* ignore */ }
        }
    }

    scheduleFlush() {
        if (!this.filePath) return
        this.dirty = true
        if (this.flushTimer) return
        if (this.flushDelayMs === 0) {
            this.flushSync()
            return
        }
        this.flushTimer = setTimeout(() => {
            this.flushTimer = null
            this.flushSync()
        }, this.flushDelayMs)
        this.flushTimer.unref?.()
    }

    flushSync() {
        if (this.flushTimer) {
            clearTimeout(this.flushTimer)
            this.flushTimer = null
        }
        if (!this.filePath || !this.dirty) return
        this.dirty = false
        const nowMs = Date.now()
        /** @type {[string, { value: any, expiresAt?: number }][]} */
        const storeEntries = []
        for (const [key, entry] of this.store.entries()) {
            if (entry.expiresAt && entry.expiresAt <= nowMs) {
                this.store.delete(key)
                continue
            }
            storeEntries.push([key, entry])
        }
        /** @type {[string, [string, number][]][]} */
        const zsetEntries = []
        for (const [key, map] of this.zsets.entries()) {
            if (map.size > 0) zsetEntries.push([key, [...map.entries()]])
        }
        try {
            fs.mkdirSync(path.dirname(this.filePath), { recursive: true })
            const tmpPath = `${this.filePath}.${process.pid}.${Date.now()}.tmp`
            fs.writeFileSync(tmpPath, JSON.stringify({ store: storeEntries, zsets: zsetEntries }), 'utf8')
            fs.renameSync(tmpPath, this.filePath)
        } catch (error) {
            this.dirty = true
            this.logger?.warn?.('[phi-plugin][astrbot-redis] 写入持久化缓存失败', error)
        }
    }

    async flush() {
        this.flushSync()
    }

    /**
     * @param {string} key
     * @param {any} value
     * @param {RedisExpireOptions} [options]
     */
    async set(key, value, options = {}) {
        const res = await super.set(key, value, options)
        this.scheduleFlush()
        return res
    }

    /**
     * @param {...(string | string[])} keys
     */
    async del(...keys) {
        const count = await super.del(...keys)
        if (count > 0) this.scheduleFlush()
        return count
    }

    /**
     * @param {string} key
     * @param {RedisZSetItem} item
     */
    async zAdd(key, item) {
        const res = await super.zAdd(key, item)
        this.scheduleFlush()
        return res
    }

    /**
     * @param {string} key
     * @param {string} value
     */
    async zRem(key, value) {
        const res = await super.zRem(key, value)
        if (res > 0) this.scheduleFlush()
        return res
    }

    async close() {
        this.flushSync()
    }
}
