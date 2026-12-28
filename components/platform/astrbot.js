import fs from 'node:fs'
import path from 'node:path'
import { randomUUID } from 'node:crypto'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import chokidar from 'chokidar'
import AstrBotRedis from './astrbotRedis.js'
import { setPlatformAdapter } from './state.js'
import { tempPath, dataPath } from '../../model/filesystem/path.js'

/** @import {PhiSegment, PlatformAdapter, PlatformEvent, PlatformLogger, PlatformMessageInput, PlatformMessageOutput, PlatformPluginConfig, PlatformRendererConfig} from './types.js' */

const require = createRequire(import.meta.url)

const rawSessionSymbol = Symbol('phi.astrbotSession')
const wrappedSymbol = Symbol('phi.astrbotWrapped')
const replyTrackerSymbol = Symbol('phi.astrbotReplyTracker')
const contextStoreSymbol = Symbol('phi.astrbotContexts')
const adapterOwnerSymbol = Symbol('phi.astrbotAdapterOwner')
const taskOwnerSymbol = Symbol('phi.astrbotTaskOwner')

/** @type {AstrBotRuntimeAdapter | undefined} */
let activeAstrBotAdapter

/**
 * @typedef {object} AstrBotRpcBridge
 * @property {(method: string, params?: Record<string, any>) => Promise<any>} request
 * @property {(method: string, params?: Record<string, any>) => void} notify
 */

/**
 * @typedef {object} AstrBotAdapterOptions
 * @property {string} [rootPath]
 * @property {string} [dataDir]
 * @property {string} [tempDir]
 * @property {string} [renderBackend='auto']
 * @property {boolean} [hasPlaywright=false]
 * @property {string} [chromiumPath='']
 * @property {string} [packageVersion='astrbot']
 * @property {string} [botNickname='AstrBot']
 * @property {boolean} [allowPlainPrefixInPrivate=true]
 * @property {boolean} [blockAfterHandled=true]
 * @property {import('./types.js').PlatformRedis} [redis]
 * @property {PlatformLogger} [logger]
 */

/**
 * @typedef {PlatformAdapter & {
 *   fromAstrBotEvent(payload: Record<string, any>): PlatformEvent,
 *   updateRuntimeOptions(patch: Partial<AstrBotAdapterOptions>): void,
 *   getActiveContextCount(): number,
 *   stop(): void,
 *   drain(): Promise<void>,
 *   close(): Promise<void>,
 *   trackRenderer(renderer: AstrBotRendererBase): void,
 *   trackInstance(instance: any): void,
 *   trackTimer(timer: ReturnType<typeof setTimeout>): void,
 *   releaseTimer(timer: ReturnType<typeof setTimeout>): void,
 *   isStopped(): boolean,
 *   runTask(callback: Function, receiver: any, args: any[]): Promise<any>,
 *   notifyStateChange(): void,
 * }} AstrBotRuntimeAdapter
 */

/** @param {string} specifier */
function optionalRequire(specifier) {
    try {
        return require(specifier)
    } catch {
        return null
    }
}

/** @param {string} specifier */
function canResolve(specifier) {
    try {
        require.resolve(specifier)
        return true
    } catch {
        return false
    }
}

/** @param {string} dirname */
function mkdirs(dirname) {
    if (fs.existsSync(dirname)) return true
    fs.mkdirSync(dirname, { recursive: true })
    return true
}

/** @param {unknown} value */
function stringifyId(value) {
    return value === undefined || value === null ? '' : String(value)
}

/** @param {unknown} platformName */
function isQQOfficialPlatform(platformName) {
    return /^qq[-_ ]?official/i.test(String(platformName || '').trim())
}

/** @param {unknown} value */
function asArray(value) {
    return Array.isArray(value) ? value : [value]
}

/** @param {fs.Stats} stat */
const templateIdentity = stat => `${stat.dev}:${stat.ino}:${stat.mtimeMs}:${stat.ctimeMs}:${stat.size}`

/** @param {Buffer} bytes */
function detectImageExt(bytes) {
    if (bytes.length >= 8 && bytes.subarray(0, 8).equals(Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]))) return 'png'
    if (bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return 'jpg'
    if (bytes.length >= 6 && /^GIF8[79]a$/.test(bytes.subarray(0, 6).toString('ascii'))) return 'gif'
    if (bytes.length >= 12 && bytes.subarray(0, 4).toString('ascii') === 'RIFF' && bytes.subarray(8, 12).toString('ascii') === 'WEBP') return 'webp'
    return 'png'
}

/**
 * 将图片数据归一化为可跨 IPC 传输的片段：二进制 Buffer 写入临时目录传路径，URL / 本地路径直接传递。
 * @param {unknown} data
 * @param {string} outboundDir
 */
function serializeImageData(data, outboundDir) {
    /** @type {Buffer | undefined} */
    let bytes
    if (Buffer.isBuffer(data)) {
        bytes = data
    } else if (data instanceof ArrayBuffer) {
        bytes = Buffer.from(data)
    } else if (ArrayBuffer.isView(data)) {
        bytes = Buffer.from(data.buffer, data.byteOffset, data.byteLength)
    } else if (typeof data === 'string') {
        if (data.startsWith('base64://')) {
            bytes = Buffer.from(data.slice(9), 'base64')
        } else if (/^data:image\/[a-zA-Z0-9.+-]+;base64,/.test(data)) {
            const idx = data.indexOf(',')
            bytes = Buffer.from(data.slice(idx + 1), 'base64')
        } else if (/^https?:\/\//i.test(data)) {
            return { type: 'image', url: data }
        } else if (data.startsWith('file://')) {
            try {
                return { type: 'image', path: fileURLToPath(data), temp: false }
            } catch {
                return { type: 'image', url: data }
            }
        } else if (data.trim()) {
            return { type: 'image', path: path.resolve(data), temp: false }
        }
    }

    if (bytes && bytes.length > 0) {
        mkdirs(outboundDir)
        const ext = detectImageExt(bytes)
        const outPath = path.join(outboundDir, `${randomUUID()}.${ext}`)
        fs.writeFileSync(outPath, bytes)
        return { type: 'image', path: outPath, temp: true }
    }
    return null
}

/**
 * 将 phi-plugin 各类消息对象（字符串、PhiSegment、嵌套数组）归一化为结构化片段数组。
 * @param {unknown} message
 * @param {string} outboundDir
 * @returns {Array<Record<string, any>>}
 */
export function serializeAstrBotMessage(message, outboundDir) {
    /** @type {Array<Record<string, any>>} */
    const out = []

    /** @param {unknown} item */
    const visit = item => {
        if (item === false || item === null || item === undefined || item === '') return
        if (Array.isArray(item)) {
            for (const sub of item) visit(sub)
            return
        }
        if (typeof item === 'string' || typeof item === 'number' || typeof item === 'boolean') {
            out.push({ type: 'text', text: String(item) })
            return
        }
        if (Buffer.isBuffer(item) || item instanceof ArrayBuffer || ArrayBuffer.isView(item)) {
            const img = serializeImageData(item, outboundDir)
            if (img) out.push(img)
            return
        }
        if (typeof item === 'object') {
            if ('__phiSegment' in item) {
                const seg = /** @type {PhiSegment} */ (item)
                if (seg.type === 'image') {
                    const img = serializeImageData(seg.data, outboundDir)
                    if (img) out.push(img)
                } else if (seg.type === 'at') {
                    out.push({ type: 'at', userId: stringifyId(seg.userId) })
                } else if (seg.type === 'markdown') {
                    out.push({ type: 'text', text: String(seg.text ?? '') })
                } else if (seg.type === 'text') {
                    out.push({ type: 'text', text: String(seg.text ?? '') })
                } else if (seg.type === 'button') {
                    const text = (seg.rows || []).flat().map(btn => btn?.text || btn?.label || '').filter(Boolean).join(' ')
                    if (text) out.push({ type: 'text', text })
                }
                return
            }
            const obj = /** @type {Record<string, any>} */ (item)
            if (obj.type === 'image' && (obj.path || obj.url || obj.file || obj.data)) {
                const img = obj.path || obj.url ? { type: 'image', path: obj.path, url: obj.url, temp: Boolean(obj.temp) } : serializeImageData(obj.file || obj.data, outboundDir)
                if (img) out.push(img)
                return
            }
            if (obj.type === 'at' && (obj.userId || obj.qq)) {
                out.push({ type: 'at', userId: stringifyId(obj.userId || obj.qq) })
                return
            }
            if (obj.type === 'text' && typeof obj.text === 'string') {
                out.push({ type: 'text', text: obj.text })
                return
            }
            if (typeof obj.text === 'string') {
                out.push({ type: 'text', text: obj.text })
                return
            }
            if (typeof obj.content === 'string') {
                out.push({ type: 'text', text: obj.content })
                return
            }
        }
        out.push({ type: 'text', text: String(item) })
    }

    visit(message)
    return out
}

/** @param {any} instance @param {string} key @param {AstrBotRuntimeAdapter} owner */
function trackHandler(instance, key, owner) {
    const handler = instance[key]
    if (typeof handler !== 'function' || handler[taskOwnerSymbol] === owner) return
    const wrapped = /** @this {any} @param {...any} args */ function (...args) {
        return owner.runTask(handler, this, args)
    }
    wrapped[taskOwnerSymbol] = owner
    instance[key] = wrapped
}

/** @param {PlatformEvent} e @param {boolean} isGroup */
function contextKey(e, isGroup) {
    const plat = e.platform || 'astrbot'
    if (isGroup) return `${plat}:group:${e.group_id || e.groupId || e.chatId || ''}`
    return `${plat}:user:${e.group_id || e.groupId || 'private'}:${e.user_id || e.userId || ''}`
}

/** @param {unknown} sentMessage @returns {string[]} */
function getMessageIds(sentMessage) {
    if (!sentMessage) return []
    if (Array.isArray(sentMessage)) return sentMessage.flatMap(getMessageIds)
    if (typeof sentMessage === 'string' || typeof sentMessage === 'number') return [String(sentMessage)]
    if (typeof sentMessage === 'object') {
        const item = /** @type {{ id?: unknown, messageId?: unknown, message_id?: unknown, messageIds?: unknown }} */ (sentMessage)
        if (Array.isArray(item.messageIds)) return item.messageIds.filter(Boolean).map(String)
        return [item.message_id, item.messageId, item.id].filter(Boolean).map(String)
    }
    return []
}

/** @param {AstrBotRpcBridge} rpc @returns {PlatformLogger} */
function createBridgeLogger(rpc) {
    /** @param {'debug'|'info'|'warn'|'error'} level @param {unknown[]} args */
    const emit = (level, args) => {
        const text = args.map(arg => {
            if (arg instanceof Error) return arg.stack || arg.message
            if (typeof arg === 'string') return arg
            try { return JSON.stringify(arg) } catch { return String(arg) }
        }).join(' ')
        try {
            rpc.notify('host.log', { level, message: text })
        } catch {
            process.stderr.write(`[${level.toUpperCase()}] ${text}\n`)
        }
    }
    return /** @type {PlatformLogger} */ ({
        mark: (...args) => emit('info', args),
        info: (...args) => emit('info', args),
        warn: (...args) => emit('warn', args),
        error: (...args) => emit('error', args),
        debug: (...args) => emit('debug', args),
        green: text => String(text ?? ''),
        red: text => String(text ?? ''),
    })
}

export class AstrBotRendererBase {
    /** @param {PlatformRendererConfig} [data] */
    constructor(data = {}) {
        this.id = data.id || 'renderer'
        this.type = data.type || 'image'
        this.render = /** @type {any} */ (this)[data.render || 'render']
        this.dir = path.join(tempPath, 'html')
        /** @type {Record<string, string>} */
        this.html = {}
        /** @type {Record<string, string>} */
        this.htmlIdentity = {}
        /** @type {Record<string, import('chokidar').FSWatcher>} */
        this.watcher = {}
        mkdirs(this.dir)
        activeAstrBotAdapter?.trackRenderer(this)
    }

    /** @param {string} tpl @param {Record<string, unknown>} data */
    async renderTemplate(tpl, data) {
        const template = optionalRequire('art-template')
        if (!template?.render) throw new Error('art-template is not available')
        return template.render(tpl, data)
    }

    /** @param {string} name @param {{ tplFile: string, saveId?: string, resPath?: string, [key: string]: unknown }} data */
    dealTpl(name, data) {
        const { tplFile, saveId = name } = data
        const targetDir = path.join(this.dir, name)
        const savePath = path.join(targetDir, `${saveId}.html`)
        let identity
        try {
            const stat = fs.statSync(tplFile)
            if (!stat.isFile()) return false
            identity = templateIdentity(stat)
        } catch {
            delete this.html[tplFile]
            delete this.htmlIdentity[tplFile]
            return false
        }
        if (!Object.hasOwn(this.html, tplFile) || this.htmlIdentity[tplFile] !== identity) {
            mkdirs(targetDir)
            let handle
            try {
                handle = fs.openSync(tplFile, 'r')
                const stat = fs.fstatSync(handle)
                this.html[tplFile] = fs.readFileSync(handle, 'utf8')
                this.htmlIdentity[tplFile] = templateIdentity(stat)
            } catch {
                return false
            } finally {
                if (handle !== undefined) fs.closeSync(handle)
            }
            this.watch(tplFile)
        } else {
            mkdirs(targetDir)
        }

        data.resPath = './resources/'
        const template = optionalRequire('art-template')
        if (!template?.render) return false
        fs.writeFileSync(savePath, template.render(this.html[tplFile], data))
        return savePath
    }

    /** @param {string} tplFile */
    watch(tplFile) {
        if (this.watcher[tplFile]) return
        const watcher = chokidar.watch(tplFile)
        const invalidate = () => {
            delete this.html[tplFile]
            delete this.htmlIdentity[tplFile]
        }
        watcher.on('change', invalidate)
        watcher.on('add', invalidate)
        watcher.on('unlink', invalidate)
        this.watcher[tplFile] = watcher
    }
}

/**
 * 创建 AstrBot 平台适配器。
 * @param {AstrBotRpcBridge} rpc
 * @param {AstrBotAdapterOptions} [options]
 * @returns {AstrBotRuntimeAdapter}
 */
export function createAstrBotAdapter(rpc, options = {}) {
    const runtimeOpts = {
        renderBackend: options.renderBackend || 'auto',
        hasPlaywright: Boolean(options.hasPlaywright),
        chromiumPath: options.chromiumPath || '',
        packageVersion: options.packageVersion || 'astrbot',
        botNickname: options.botNickname || 'AstrBot',
        allowPlainPrefixInPrivate: options.allowPlainPrefixInPrivate !== false,
        blockAfterHandled: options.blockAfterHandled !== false,
    }
    const logger = options.logger || createBridgeLogger(rpc)
    const redisPath = path.join(options.dataDir || dataPath, 'redis_store.json')
    const redis = options.redis || new AstrBotRedis({ filePath: redisPath, logger })
    const outboundDir = path.join(options.tempDir || tempPath, 'outbound')
    mkdirs(outboundDir)

    /** @type {Set<ReturnType<typeof setTimeout>>} */
    const timers = new Set()
    /** @type {Set<Map<string, any>>} */
    const contextStores = new Set()
    /** @type {Set<AstrBotRendererBase>} */
    const renderers = new Set()
    /** @type {Set<Promise<any>>} */
    const tasks = new Set()
    let stopped = false
    /** @type {Promise<void> | null} */
    let closePromise = null

    /** @type {AstrBotRuntimeAdapter} */
    const adapter = {
        name: 'astrbot',
        PluginBase: /** @type {import('./types.js').PlatformPluginBaseConstructor} */ (/** @type {unknown} */ (class AstrBotPluginBase {
            /** @type {PlatformEvent | undefined} */
            e

            /** @param {PlatformPluginConfig} [config] */
            constructor({
                name = 'your-plugin',
                dsc = 'none',
                handler,
                namespace,
                event = 'message',
                priority = 5000,
                task = [],
                rule = [],
            } = {}) {
                this.name = name
                this.dsc = dsc
                this.handler = handler
                this.namespace = namespace
                this.event = event
                this.priority = priority
                this.task = task
                this.rule = rule
                this[adapterOwnerSymbol] = activeAstrBotAdapter || adapter
                this[contextStoreSymbol] = new Map()
                this[adapterOwnerSymbol].trackInstance(this)
            }

            /** @param {PlatformMessageInput} [msg] @param {boolean} [quote] @param {Record<string, unknown>} [data] */
            reply(msg = '', quote = false, data = {}) {
                if (!this.e) return false
                return this[adapterOwnerSymbol].reply(this.e, msg, { quote, ...data })
            }

            /** @param {string} name @param {boolean} [isGroup] @param {number} [timeout] @param {string} [timeoutMsg] */
            setContext(name, isGroup = false, timeout = 0, timeoutMsg = '') {
                if (!this.e) return false
                const owner = this[adapterOwnerSymbol]
                if (owner.isStopped()) return false
                trackHandler(this, name, owner)
                const event = this.e
                const key = contextKey(this.e, isGroup)
                const store = /** @type {Map<string, any>} */ (this[contextStoreSymbol])
                const old = store.get(key)
                if (old?.timer) {
                    clearTimeout(old.timer)
                    owner.releaseTimer(old.timer)
                }
                const timer = timeout > 0
                    ? setTimeout(() => {
                        if (timer) owner.releaseTimer(timer)
                        const current = store.get(key)
                        if (!current || current.name !== name) return
                        store.delete(key)
                        owner.notifyStateChange()
                        if (timeoutMsg) owner.reply(event, timeoutMsg).catch?.(() => { })
                    }, timeout * 1000)
                    : null
                timer?.unref?.()
                if (timer) owner.trackTimer(timer)
                store.set(key, { name, isGroup, timer })
                owner.notifyStateChange()
                return true
            }

            /** @param {string} [name] @param {boolean} [isGroup] */
            finish(name = '', isGroup = false) {
                if (!this.e) return false
                const key = contextKey(this.e, isGroup)
                const store = /** @type {Map<string, any>} */ (this[contextStoreSymbol])
                const current = store.get(key)
                if (!current || (name && current.name !== name)) return false
                if (current.timer) {
                    clearTimeout(current.timer)
                    this[adapterOwnerSymbol].releaseTimer(current.timer)
                }
                store.delete(key)
                this[adapterOwnerSymbol].notifyStateChange()
                return true
            }

            /** @param {PlatformEvent} e */
            getAstrBotContext(e) {
                const store = /** @type {Map<string, any>} */ (this[contextStoreSymbol])
                return store.get(contextKey(e, false)) || store.get(contextKey(e, true))
            }
        })),
        RendererBase: /** @type {import('./types.js').PlatformRendererBaseConstructor} */ (/** @type {unknown} */ (AstrBotRendererBase)),
        redis,
        rootPath: options.rootPath || process.cwd(),
        logger,

        updateRuntimeOptions(patch) {
            Object.assign(runtimeOpts, patch)
        },

        getActiveContextCount() {
            let count = 0
            for (const store of contextStores) count += store.size
            return count
        },

        notifyStateChange() {
            try {
                rpc.notify('host.stateUpdate', { activeContextCount: this.getActiveContextCount() })
            } catch { /* ignore */ }
        },

        async getHostRenderer(name) {
            if (name !== 'astrbot') return null
            return {
                id: 'astrbot',
                type: 'image',
                /** @param {string} tplName @param {Record<string, any>} req */
                async render(tplName, req = {}) {
                    const result = await rpc.request('host.renderHtml', {
                        name: tplName,
                        htmlFile: req.htmlFile,
                        imgType: req.imgType || 'jpeg',
                        quality: req.quality ?? 90,
                        omitBackground: Boolean(req.omitBackground),
                        multiPage: Boolean(req.multiPage),
                        multiPageHeight: req.multiPageHeight || 4000,
                        timeout: req.timeout || 30000,
                    })
                    if (!result || !Array.isArray(result.images) || !result.images.length) return false
                    const buffers = result.images.map((/** @type {any} */ item) => {
                        if (typeof item === 'string') return Buffer.from(item, 'base64')
                        if (item?.path) {
                            const buf = fs.readFileSync(item.path)
                            if (item.temp) fs.promises.unlink(item.path).catch(() => { })
                            return buf
                        }
                        if (item?.base64) return Buffer.from(item.base64, 'base64')
                        throw new Error('AstrBot 宿主返回了未知图片格式')
                    })
                    return req.multiPage ? buffers : buffers[0]
                },
            }
        },

        getActiveRendererName() {
            const backend = String(runtimeOpts.renderBackend || 'auto').toLowerCase()
            if (backend === 'playwright' || backend === 'astrbot') return 'astrbot'
            if (backend === 'puppeteer') return 'puppeteer'
            if (backend === 'shotium') return 'shotium'
            // auto: 优先检测已安装的独立引擎，否则统一走 Python 宿主渲染器（Playwright / AstrBot html_render）
            if (canResolve('puppeteer') && (runtimeOpts.chromiumPath || !runtimeOpts.hasPlaywright)) return 'puppeteer'
            if (runtimeOpts.hasPlaywright) return 'astrbot'
            if (canResolve('@pixel.js/shotium')) return 'shotium'
            if (canResolve('puppeteer')) return 'puppeteer'
            return 'astrbot'
        },

        hasPuppeteerService() {
            return canResolve('puppeteer')
        },

        hasButtonSegment() {
            return false
        },

        segment: {
            image(data) {
                return { __phiSegment: true, type: 'image', data }
            },
            at(userId) {
                return { __phiSegment: true, type: 'at', userId: stringifyId(userId) }
            },
            markdown(text) {
                return { __phiSegment: true, type: 'markdown', text: String(text ?? '') }
            },
            text(text) {
                return { __phiSegment: true, type: 'text', text: String(text ?? '') }
            },
            button(...rows) {
                return { __phiSegment: true, type: 'button', rows }
            },
        },

        getBotConfig() {
            return {
                chromium_path: runtimeOpts.chromiumPath || '',
            }
        },

        getPackageVersion() {
            return runtimeOpts.packageVersion
        },

        getBotNickname(e) {
            return stringifyId(e?.bot?.nickname || runtimeOpts.botNickname || 'AstrBot')
        },

        getAdapterName(e) {
            return stringifyId(e?.platform || e?.session?.platform || 'astrbot')
        },

        isBotReady() {
            return !stopped
        },

        toPlatformMessage(message) {
            return serializeAstrBotMessage(message, outboundDir)
        },

        fromAstrBotEvent(payload) {
            const userId = stringifyId(payload.userId)
            const groupId = stringifyId(payload.groupId)
            const isPrivate = Boolean(payload.isPrivate || !groupId)
            const isGroup = !isPrivate
            const platformName = stringifyId(payload.platform || 'astrbot')
            const rawMsg = stringifyId(payload.rawMsg ?? payload.msg ?? '')
            const msg = stringifyId(payload.msg ?? rawMsg)
            const senderName = stringifyId(payload.senderName || userId || '玩家')
            const isMaster = Boolean(payload.isMaster)
            const isAdmin = Boolean(payload.isAdmin || isMaster)
            const atTargets = Array.isArray(payload.atTargets) ? payload.atTargets.map(stringifyId).filter(Boolean) : []

            /** @type {PlatformEvent} */
            const event = {
                msg,
                text: msg,
                rawMsg,
                strippedMsg: stringifyId(payload.strippedMsg ?? ''),
                user_id: userId,
                userId,
                group_id: isGroup ? groupId : undefined,
                groupId: isGroup ? groupId : undefined,
                chatId: isGroup ? groupId : userId,
                chatType: isGroup ? 'group' : 'private',
                self_id: stringifyId(payload.selfId),
                selfId: stringifyId(payload.selfId),
                isGroup,
                isPrivate,
                platform: platformName,
                isMaster,
                isAdmin,
                is_admin: isAdmin,
                at: atTargets[0] || '',
                sender: {
                    user_id: userId,
                    nickname: senderName,
                    card: senderName,
                    user_name: senderName,
                    role: payload.senderRole || (isAdmin ? 'admin' : 'member'),
                },
                member: {
                    permissions: isAdmin ? ['', 'admin'] : ['', 'member'],
                },
                bot: {
                    nickname: stringifyId(payload.botNickname || runtimeOpts.botNickname || 'AstrBot'),
                    adapter: platformName,
                },
                session: {
                    eventId: stringifyId(payload.eventId),
                    unifiedMsgOrigin: stringifyId(payload.unifiedMsgOrigin),
                    messageId: stringifyId(payload.messageId),
                    platform: platformName,
                    platformId: stringifyId(payload.platformId),
                },
            }

            Object.defineProperty(event, rawSessionSymbol, {
                value: event.session,
                enumerable: false,
                configurable: true,
            })
            /** @type {{ replied: boolean, pending: Set<Promise<any>>, resolvers: Array<() => void> }} */
            const replyTracker = { replied: false, pending: new Set(), resolvers: [] }
            Object.defineProperty(event, replyTrackerSymbol, {
                value: replyTracker,
                enumerable: false,
                configurable: true,
            })
            event.reply = (replyMsg = '', quote = false, data = {}) => this.reply(event, replyMsg, { quote, ...data })
            return this.wrapEvent(event)
        },

        wrapEvent(e) {
            if (!e) return e
            const event = /** @type {any} */ (e)
            if (event[wrappedSymbol]) return e
            event.platform = event.platform || this.getAdapterName(event)
            event.userId = event.userId || event.user_id
            event.chatId = event.chatId || event.group_id || event.user_id
            event.chatType = event.chatType || (event.isGroup ? 'group' : 'private')
            event.text = event.text || event.msg || ''
            if (!event.reply) event.reply = (msg = '', quote = false, data = {}) => this.reply(event, msg, { quote, ...data })
            Object.defineProperty(event, wrappedSymbol, {
                value: true,
                enumerable: false,
                configurable: true,
            })
            return event
        },

        cloneEvent(e, patch = {}) {
            const cloned = { ...e, ...patch }
            const session = /** @type {any} */ (e)?.[rawSessionSymbol] || e?.session
            if (session) {
                Object.defineProperty(cloned, rawSessionSymbol, {
                    value: session,
                    enumerable: false,
                    configurable: true,
                })
            }
            const tracker = /** @type {any} */ (e)?.[replyTrackerSymbol]
            if (tracker) {
                Object.defineProperty(cloned, replyTrackerSymbol, {
                    value: tracker,
                    enumerable: false,
                    configurable: true,
                })
            }
            cloned.reply = (msg = '', quote = false, data = {}) => this.reply(cloned, msg, { quote, ...data })
            return /** @type {any} */ (this.wrapEvent(cloned))
        },

        async reply(e, msg = '', options = {}) {
            if (!e || !msg) return false
            const event = this.wrapEvent(e)
            const session = /** @type {any} */ (event)?.[rawSessionSymbol] || event?.session || {}
            const tracker = /** @type {{ replied: boolean, pending: Set<Promise<any>>, resolvers: Array<() => void> } | undefined} */ (
                /** @type {any} */ (event)?.[replyTrackerSymbol]
            )
            const segments = this.toPlatformMessage(msg)
            if (!segments.length) return false
            const quote = Boolean(options.quote)
            const recallSeconds = Number(options.recallMsg || 0)
            const rpcPromise = rpc.request('host.reply', {
                eventId: stringifyId(session.eventId),
                unifiedMsgOrigin: stringifyId(session.unifiedMsgOrigin),
                platform: stringifyId(event.platform),
                groupId: stringifyId(event.group_id || event.groupId),
                userId: stringifyId(event.user_id || event.userId),
                isGroup: Boolean(event.isGroup),
                quote,
                messageId: stringifyId(session.messageId),
                segments,
            })
            if (tracker) {
                tracker.pending.add(rpcPromise)
                rpcPromise.finally(() => {
                    tracker.pending.delete(rpcPromise)
                    tracker.replied = true
                    const resolvers = tracker.resolvers.splice(0)
                    for (const resolve of resolvers) resolve()
                })
            }
            const sent = await rpcPromise
            if (sent && recallSeconds > 0 && !stopped) {
                const timer = setTimeout(() => {
                    timers.delete(timer)
                    this.recall(event, sent).catch?.(() => { })
                }, recallSeconds * 1000)
                timer.unref?.()
                timers.add(timer)
            }
            return sent
        },

        async sendWithAt(e, msg, quote = false, data = {}) {
            if (e?.isGroup && !isQQOfficialPlatform(e?.platform)) {
                const at = this.segment.at(e.user_id || e.userId || '')
                if (typeof msg === 'string') return this.reply(e, [at, ` ${msg}`], { quote, ...data })
                return this.reply(e, [at, ...asArray(msg)], { quote, ...data })
            }
            return this.reply(e, msg, { quote, ...data })
        },

        async pickMember(e, userId) {
            const uid = stringifyId(userId)
            return {
                user_id: uid,
                nickname: uid,
                card: uid,
                sendMsg: message => this.sendPrivate(e, message),
            }
        },

        async sendPrivate(e, msg) {
            const event = this.wrapEvent(e)
            const session = /** @type {any} */ (event)?.[rawSessionSymbol] || event?.session || {}
            const userId = stringifyId(event?.user_id || event?.userId)
            if (!userId) return false
            const segments = this.toPlatformMessage(msg)
            if (!segments.length) return false
            return rpc.request('host.sendPrivate', {
                eventId: stringifyId(session.eventId),
                platform: stringifyId(event.platform),
                userId,
                segments,
            })
        },

        relpyPrivate(userId, msg, botId) {
            const uid = stringifyId(userId)
            if (!uid) return false
            const segments = this.toPlatformMessage(msg)
            if (!segments.length) return false
            return rpc.request('host.sendPrivate', {
                userId: uid,
                botId: stringifyId(botId),
                segments,
            })
        },

        async sendToChat(target, msg) {
            const segments = this.toPlatformMessage(msg)
            if (!segments.length) return false
            try {
                const ok = await rpc.request('host.sendToChat', { target, segments })
                return Boolean(ok)
            } catch (error) {
                logger.warn('[phi-plugin][astrbot] sendToChat 失败', error)
                return false
            }
        },

        async recall(e, sentMessage) {
            const session = /** @type {any} */ (e)?.[rawSessionSymbol] || e?.session || {}
            const messageIds = getMessageIds(sentMessage)
            if (!messageIds.length) return false
            try {
                return Boolean(await rpc.request('host.recall', {
                    eventId: stringifyId(session.eventId),
                    unifiedMsgOrigin: stringifyId(session.unifiedMsgOrigin),
                    messageIds,
                }))
            } catch {
                return false
            }
        },

        async makeForwardMsg(_e, msg = [], dec) {
            /** @type {any[]} */
            const combined = []
            if (dec) combined.push(String(dec))
            for (const item of asArray(msg)) {
                if (item === false || item === null || item === undefined || item === '') continue
                if (combined.length) combined.push('\n')
                combined.push(item)
            }
            return combined
        },

        sleep(ms) {
            return new Promise(resolve => setTimeout(resolve, ms))
        },

        async downFile(url, file) {
            if (typeof fetch !== 'function') return false
            const response = await fetch(url)
            if (!response.ok) return false
            mkdirs(path.dirname(file))
            fs.writeFileSync(file, Buffer.from(await response.arrayBuffer()))
            return true
        },

        mkdirs,

        async uploadFile(e, file, filename) {
            const session = /** @type {any} */ (e)?.[rawSessionSymbol] || e?.session || {}
            let filePath = ''
            let temp = false
            if (Buffer.isBuffer(file)) {
                mkdirs(outboundDir)
                const safeName = (filename || `${randomUUID()}.bin`).replace(/[/\\]/g, '_')
                filePath = path.join(outboundDir, `${randomUUID()}_${safeName}`)
                fs.writeFileSync(filePath, file)
                temp = true
            } else if (typeof file === 'string') {
                filePath = path.resolve(file)
            } else {
                return false
            }
            return rpc.request('host.uploadFile', {
                eventId: stringifyId(session.eventId),
                unifiedMsgOrigin: stringifyId(session.unifiedMsgOrigin),
                path: filePath,
                filename: filename || path.basename(filePath),
                temp,
            })
        },

        async restartBot(e) {
            const session = /** @type {any} */ (e)?.[rawSessionSymbol] || e?.session || {}
            try {
                return await rpc.request('host.restart', {
                    eventId: stringifyId(session.eventId),
                    unifiedMsgOrigin: stringifyId(session.unifiedMsgOrigin),
                })
            } catch {
                return false
            }
        },

        trackRenderer(renderer) { renderers.add(renderer) },
        trackInstance(instance) { contextStores.add(instance[contextStoreSymbol]) },
        trackTimer(timer) { timers.add(timer) },
        releaseTimer(timer) { timers.delete(timer) },
        isStopped() { return stopped },

        async runTask(callback, receiver, args) {
            if (stopped) return false
            const task = Promise.resolve(callback.apply(receiver, args))
            tasks.add(task)
            try { return await task } finally { tasks.delete(task) }
        },

        stop() {
            stopped = true
            for (const timer of timers) clearTimeout(timer)
            timers.clear()
            for (const store of contextStores) store.clear()
        },

        async drain(timeoutMs = 3000) {
            if (!tasks.size) return
            /** @type {ReturnType<typeof setTimeout> | undefined} */
            let timer
            try {
                await Promise.race([
                    Promise.allSettled([...tasks]),
                    new Promise(resolve => {
                        timer = setTimeout(resolve, timeoutMs)
                        timer.unref?.()
                    }),
                ])
            } finally {
                if (timer) clearTimeout(timer)
            }
        },

        close() {
            if (closePromise) return closePromise
            this.stop()
            closePromise = (async () => {
                await this.drain()
                if (typeof /** @type {any} */ (redis).close === 'function') {
                    await /** @type {any} */ (redis).close()
                }
                const watchers = new Set([...renderers].flatMap(renderer => Object.values(renderer.watcher)))
                await Promise.allSettled([...watchers].map(watcher => watcher.close()))
                for (const renderer of renderers) {
                    renderer.watcher = {}
                    renderer.html = {}
                    renderer.htmlIdentity = {}
                }
                renderers.clear()
                contextStores.clear()
                if (activeAstrBotAdapter === adapter) activeAstrBotAdapter = undefined
            })()
            return closePromise
        },
    }

    return adapter
}

/**
 * 创建并绑定 AstrBot 平台适配器。
 * @param {AstrBotRpcBridge} rpc
 * @param {AstrBotAdapterOptions} [options]
 */
export function useAstrBotAdapter(rpc, options = {}) {
    const adapter = createAstrBotAdapter(rpc, options)
    activeAstrBotAdapter = adapter
    return /** @type {AstrBotRuntimeAdapter} */ (setPlatformAdapter(adapter))
}

/** @param {RegExp} regexp */
function isCatchAllRule(regexp) {
    const src = regexp.source.trim()
    return src === '^.*$' || src === '.*' || src === '^.+$'
}

/** @param {RegExp} regexp @param {string} message */
function matches(regexp, message) {
    regexp.lastIndex = 0
    return regexp.test(message)
}

/** @param {PlatformEvent} e @param {string | undefined} permission */
function hasPermission(e, permission) {
    if (!permission || permission === 'all') return true
    if (permission === 'master') return Boolean(e.isMaster)
    if (permission === 'owner' || permission === 'admin') return Boolean(e.isMaster || e.isAdmin || e.is_admin)
    return true
}

/**
 * 实例化全部业务 App，并构建 AstrBot 消息分发器与定时任务句柄。
 * @param {Record<string, any>} apps
 * @param {AstrBotRuntimeAdapter} adapter
 * @param {{ blockAfterHandled?: boolean, allowPlainPrefixInPrivate?: boolean }} [options]
 */
export function createAstrBotDispatcher(apps, adapter, options = {}) {
    const entries = Object.entries(apps)
        .map(([key, App]) => ({ key, instance: typeof App === 'function' ? new App() : App }))
        .filter(({ instance }) => Boolean(instance))
        .sort((a, b) => Number(a.instance.priority ?? 5000) - Number(b.instance.priority ?? 5000))

    /** @type {{ key: string, instance: any, fnc: string, regexp: RegExp, permission?: string }[]} */
    const commandRules = []
    /** @type {{ key: string, instance: any, fnc: string, regexp: RegExp, permission?: string }[]} */
    const passiveListeners = []
    /** @type {ReturnType<typeof setInterval>[]} */
    const intervals = []

    for (const { key, instance } of entries) {
        const handlers = new Set()
        for (const rule of instance.rule || []) {
            if (!rule?.fnc || typeof instance[rule.fnc] !== 'function') continue
            handlers.add(rule.fnc)
            const regexp = rule.reg instanceof RegExp ? rule.reg : new RegExp(rule.reg)
            const target = isCatchAllRule(regexp) ? passiveListeners : commandRules
            target.push({ key, instance, fnc: rule.fnc, regexp, permission: rule.permission })
        }

        const taskList = Array.isArray(instance.task)
            ? instance.task
            : (instance.task ? [instance.task] : [])
        for (const task of taskList) {
            if (!task) continue
            if (typeof task.fnc === 'string') handlers.add(task.fnc)
        }
        for (const fncName of handlers) {
            trackHandler(instance, fncName, adapter)
        }

        // 注册固定周期定时任务（如 API 心跳与正式别名同步）
        for (const task of taskList) {
            if (!task) continue
            const handler = typeof task.fnc === 'string' ? instance[task.fnc] : task.fnc
            if (!Number.isFinite(task.interval) || task.interval <= 0 || typeof handler !== 'function') continue
            let running = false
            const timer = setInterval(async () => {
                if (adapter.isStopped() || running) return
                running = true
                try {
                    await adapter.runTask(handler, instance, [])
                } catch (error) {
                    adapter.logger.warn(`[phi-plugin] AstrBot 定时任务失败：${task.name || instance.name}`, error)
                } finally {
                    running = false
                }
            }, task.interval)
            timer.unref?.()
            intervals.push(timer)
        }
    }

    let allowPlainPrefixInPrivate = options.allowPlainPrefixInPrivate !== false
    let blockAfterHandled = options.blockAfterHandled !== false

    /**
     * 执行单个业务处理函数：
     * - 正常短任务等待完成并排空未 await 的 reply Promise；
     * - 长周期交互任务（如开字母 300s 等待循环、TapTap 扫码轮询）在发出首条回复后自动转入后台，
     *   避免阻塞 AstrBot 消息分发管线。
     * @param {any} instance
     * @param {string} fnc
     * @param {PlatformEvent} e
     * @returns {Promise<{ handled: boolean, background?: boolean }>}
     */
    async function invokeHandler(instance, fnc, e) {
        const tracker = /** @type {{ replied: boolean, pending: Set<Promise<any>>, resolvers: Array<() => void> } | undefined} */ (
            /** @type {any} */ (e)?.[replyTrackerSymbol]
        )
        let settled = false
        let resolvedValue
        const taskPromise = Promise.resolve()
            .then(() => instance[fnc](e))
            .then(
                value => {
                    settled = true
                    resolvedValue = value
                    return { done: true, value }
                },
                error => {
                    settled = true
                    adapter.logger.error(`[phi-plugin] 处理函数 ${fnc} 执行异常`, error)
                    return { done: true, value: true }
                },
            )

        const waitForFirstReply = tracker
            ? new Promise(resolve => {
                if (tracker.replied) {
                    resolve({ done: false })
                    return
                }
                tracker.resolvers.push(() => resolve({ done: false }))
            })
            : taskPromise

        const first = /** @type {{ done: boolean, value?: any }} */ (await Promise.race([taskPromise, waitForFirstReply]))
        if (!first.done) {
            // 首条回复已发送；再等待短暂窗口，让短任务自然结束，长周期循环（如猜歌/扫码）平滑转入后台。
            /** @type {ReturnType<typeof setTimeout> | undefined} */
            let settleTimer
            try {
                await Promise.race([
                    taskPromise,
                    new Promise(resolve => {
                        settleTimer = setTimeout(resolve, 150)
                        settleTimer.unref?.()
                    }),
                ])
            } finally {
                if (settleTimer) clearTimeout(settleTimer)
            }
        }

        if (tracker && tracker.pending.size) {
            await Promise.allSettled([...tracker.pending])
        }

        if (!settled) {
            return { handled: true, background: true }
        }
        return { handled: resolvedValue !== false || Boolean(tracker?.replied), background: false }
    }

    return {
        appCount: entries.length,
        ruleCount: commandRules.length + passiveListeners.length,

        /** @param {{ allowPlainPrefixInPrivate?: boolean, blockAfterHandled?: boolean }} patch */
        updateOptions(patch) {
            if (typeof patch.allowPlainPrefixInPrivate === 'boolean') allowPlainPrefixInPrivate = patch.allowPlainPrefixInPrivate
            if (typeof patch.blockAfterHandled === 'boolean') blockAfterHandled = patch.blockAfterHandled
        },

        /**
         * 分发一条来自 AstrBot 的消息事件。
         * @param {Record<string, any>} payload
         * @returns {Promise<{ handled: boolean, block: boolean, background?: boolean, matchedBy?: string }>}
         */
        async dispatch(payload) {
            const e = adapter.fromAstrBotEvent(payload)
            const rawMsg = String(payload.rawMsg ?? payload.msg ?? '')
            const trimmedRaw = rawMsg.trim()
            const strippedMsg = String(payload.strippedMsg ?? '').trim()
            const isWake = Boolean(payload.isWake)

            // 1. 优先响应活跃多轮上下文（如重名选曲序号、解绑确认、标签分类选择等）
            for (const { key, instance } of entries) {
                const ctx = instance.getAstrBotContext?.(e)
                if (!ctx || typeof instance[ctx.name] !== 'function') continue
                e.msg = e.text = trimmedRaw || strippedMsg
                instance.e = e
                const outcome = await invokeHandler(instance, ctx.name, e)
                if (outcome.handled) {
                    return { handled: true, block: blockAfterHandled, background: outcome.background, matchedBy: `${key}.${ctx.name}:context` }
                }
            }

            // 2. 匹配命令规则（同时兼容原样 #/phi、AstrBot 剥离 / 后的 strippedMsg 以及私聊/唤醒省略前缀）
            /** @type {string[]} */
            const candidates = []
            const pushCandidate = (/** @type {string} */ value) => {
                if (value && !candidates.includes(value)) candidates.push(value)
            }
            pushCandidate(rawMsg)
            pushCandidate(trimmedRaw)
            if (strippedMsg) {
                pushCandidate(strippedMsg)
                if (!/^[#/\u6760\u521a\u94a2\u7eb2]/.test(strippedMsg) && (isWake || (e.isPrivate && allowPlainPrefixInPrivate))) {
                    pushCandidate(`/${strippedMsg}`)
                }
            }
            if (trimmedRaw && !/^[#/\u6760\u521a\u94a2\u7eb2]/.test(trimmedRaw) && (isWake || (e.isPrivate && allowPlainPrefixInPrivate))) {
                pushCandidate(`/${trimmedRaw}`)
            }

            for (const rule of commandRules) {
                const matchedText = candidates.find(candidate => matches(rule.regexp, candidate))
                if (!matchedText) continue
                if (!hasPermission(e, rule.permission)) continue
                e.msg = e.text = matchedText
                rule.instance.e = e
                const outcome = await invokeHandler(rule.instance, rule.fnc, e)
                if (outcome.handled) {
                    return { handled: true, block: blockAfterHandled, background: outcome.background, matchedBy: `${rule.key}.${rule.fnc}` }
                }
            }

            // 3. 匹配被动监听器（如进行中的猜曲绘/开字母/提示猜曲/弗一把作答）
            for (const listener of passiveListeners) {
                if (!trimmedRaw || !matches(listener.regexp, trimmedRaw)) continue
                if (!hasPermission(e, listener.permission)) continue
                e.msg = e.text = trimmedRaw
                listener.instance.e = e
                const outcome = await invokeHandler(listener.instance, listener.fnc, e)
                if (outcome.handled) {
                    return { handled: true, block: blockAfterHandled, background: outcome.background, matchedBy: `${listener.key}.${listener.fnc}:listener` }
                }
            }

            return { handled: false, block: false }
        },

        stop() {
            for (const timer of intervals) clearInterval(timer)
            intervals.length = 0
        },
    }
}

export default createAstrBotAdapter
