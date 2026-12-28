/**
 * Phi-Plugin AstrBot Node.js 桥接进程入口。
 * 通过标准输入/输出的 NDJSON JSON-RPC 2.0 协议与 Python AstrBot 插件双向通信。
 * 所有 console / process.stdout.write 日志均重定向至 stderr，保证协议流绝对纯净。
 */
import readline from 'node:readline'
import util from 'node:util'

process.env.ASTRBOT_PHI_BRIDGE = '1'

/** @type {(chunk: string) => boolean} */
const rawStdoutWrite = process.stdout.write.bind(process.stdout)

// 屏蔽第三方库或业务模块直接写入 stdout，统一转发到 stderr 供 AstrBot 日志采集
const stdoutAny = /** @type {any} */ (process.stdout)
stdoutAny.write = (/** @type {any} */ chunk, /** @type {any} */ encoding, /** @type {any} */ cb) =>
    process.stderr.write(chunk, encoding, cb)
for (const method of ['log', 'info', 'warn', 'error', 'debug']) {
    const consoleAny = /** @type {any} */ (console)
    consoleAny[method] = (/** @type {any[]} */ ...args) => {
        process.stderr.write(`[node:${method}] ${util.format(...args)}\n`)
    }
}

/** @param {Record<string, any>} payload */
function sendFrame(payload) {
    rawStdoutWrite(`${JSON.stringify(payload)}\n`)
}

let nextRpcId = 1
/** @type {Map<number, { resolve: (v: any) => void, reject: (e: Error) => void, timer: ReturnType<typeof setTimeout> }>} */
const pendingRequests = new Map()

const rpc = {
    /**
     * 向 Python 宿主发起 RPC 请求。
     * @param {string} method
     * @param {Record<string, any>} [params]
     * @param {number} [timeoutMs=120000]
     */
    request(method, params = {}, timeoutMs = 120000) {
        const id = nextRpcId++
        return new Promise((resolve, reject) => {
            const timer = setTimeout(() => {
                pendingRequests.delete(id)
                reject(new Error(`AstrBot RPC timeout (${timeoutMs}ms): ${method}`))
            }, timeoutMs)
            timer.unref?.()
            pendingRequests.set(id, { resolve, reject, timer })
            sendFrame({ jsonrpc: '2.0', id, method, params })
        })
    },
    /**
     * 向 Python 宿主发送单向通知。
     * @param {string} method
     * @param {Record<string, any>} [params]
     */
    notify(method, params = {}) {
        sendFrame({ jsonrpc: '2.0', method, params })
    },
}

/** @type {ReturnType<typeof import('./components/platform/astrbot.js').useAstrBotAdapter> | undefined} */
let adapter
/** @type {ReturnType<typeof import('./components/platform/astrbot.js').createAstrBotDispatcher> | undefined} */
let dispatcher
/** @type {Record<string, any>} */
let loadedApps = {}
/** @type {import('./model/render/picmodle.js').PicModel | undefined} */
let rendererPool
/** @type {(() => void) | undefined} */
let unbindHostSettings
/** @type {Record<string, any>} */
const resources = {}
const sessionOwner = Symbol('astrbot.session')
let initialized = false
let shuttingDown = false
const startedAt = Date.now()
let currentCmdHead = ''

/**
 * 启动并初始化 phi-plugin 核心业务模块。
 * @param {Record<string, any>} params
 */
async function handleInitialize(params = {}) {
    if (initialized) return getStatus()

    const { useAstrBotAdapter, createAstrBotDispatcher } = await import('./components/platform/astrbot.js')
    const { bindHostSettings, updateHostSettings } = await import('./components/settings/host.js')

    const settings = params.settings || {}
    const runtimeOptions = {
        rootPath: params.rootPath || process.cwd(),
        dataDir: params.dataDir,
        tempDir: params.tempDir,
        renderBackend: params.renderBackend || 'auto',
        hasPlaywright: Boolean(params.hasPlaywright),
        chromiumPath: params.chromiumPath || '',
        packageVersion: params.packageVersion || 'astrbot',
        botNickname: params.botNickname || 'AstrBot',
        allowPlainPrefixInPrivate: params.allowPlainPrefixInPrivate !== false,
        blockAfterHandled: params.blockAfterHandled !== false,
    }

    adapter = useAstrBotAdapter(rpc, runtimeOptions)
    unbindHostSettings = bindHostSettings(settings, values => {
        rpc.notify('host.configChanged', { settings: values })
    })

    resources.watchers = (await import('./components/FileWatcherRegistry.js')).default
    resources.Config = (await import('./components/Config.js')).default
    resources.Config.config = {}
    resources.Config.initCfg()
    resources.Version = (await import('./components/Version.js')).default
    resources.Version.reopen()
    resources.info = (await import('./model/game/getInfo.js')).default
    rendererPool = (await import('./model/render/picmodle.js')).default

    await rendererPool.beginSession(sessionOwner)

    resources.themes = (await import('./model/theme/manager.js')).default
    if (!resources.watchers.entries.has('b19:themes')) {
        await resources.themes.init()
    }

    const { apps } = await import('./runtime.js')
    loadedApps = apps
    currentCmdHead = String(resources.Config.getUserCfg('config', 'cmdhead') ?? '')

    dispatcher = createAstrBotDispatcher(loadedApps, adapter, {
        allowPlainPrefixInPrivate: runtimeOptions.allowPlainPrefixInPrivate,
        blockAfterHandled: runtimeOptions.blockAfterHandled,
    })

    // 若之前设置存在更新，确保同步最新值
    if (Object.keys(settings).length) {
        updateHostSettings(settings)
        rendererPool.refreshRenderers()
    }

    initialized = true
    return getStatus()
}

/** @param {Record<string, any>} params */
async function handleConfigUpdate(params = {}) {
    if (!initialized || !adapter) return { ok: false, reason: 'not_initialized' }
    const { updateHostSettings } = await import('./components/settings/host.js')
    const { createAstrBotDispatcher } = await import('./components/platform/astrbot.js')

    if (params.runtime) {
        adapter.updateRuntimeOptions(params.runtime)
        dispatcher?.updateOptions(params.runtime)
    }
    if (params.settings && typeof params.settings === 'object') {
        updateHostSettings(params.settings)
    }
    rendererPool?.refreshRenderers()

    const nextCmdHead = String(resources.Config?.getUserCfg('config', 'cmdhead') ?? '')
    if (nextCmdHead !== currentCmdHead) {
        currentCmdHead = nextCmdHead
        dispatcher?.stop()
        dispatcher = createAstrBotDispatcher(loadedApps, adapter, {
            allowPlainPrefixInPrivate: params.runtime?.allowPlainPrefixInPrivate,
            blockAfterHandled: params.runtime?.blockAfterHandled,
        })
    }
    return { ok: true, status: getStatus() }
}

function getStatus() {
    const rendererSettings = rendererPool?.getRendererSettings?.()
    return {
        initialized,
        version: resources.Version?.ver || '',
        phigrosVersion: resources.Version?.phigros || '',
        nodeVersion: process.version,
        appCount: dispatcher?.appCount || 0,
        ruleCount: dispatcher?.ruleCount || 0,
        activeContextCount: adapter?.getActiveContextCount?.() || 0,
        cmdhead: currentCmdHead,
        renderer: rendererSettings
            ? {
                requested: rendererSettings.requested,
                active: rendererSettings.renderer,
                source: rendererSettings.source,
                concurrency: rendererSettings.count,
            }
            : null,
        uptimeSeconds: Math.floor((Date.now() - startedAt) / 1000),
    }
}

async function handleShutdown() {
    if (shuttingDown) return { ok: true }
    shuttingDown = true
    try {
        dispatcher?.stop()
        adapter?.stop()
        await adapter?.drain()
        await rendererPool?.endSession(sessionOwner)
    } finally {
        const closers = [
            () => adapter?.close(),
            () => resources.info?.close(),
            () => resources.Config?.close(),
            () => resources.Version?.close(),
            () => resources.watchers?.closeAll(),
        ]
        for (const close of closers) {
            try { await close() } catch { /* ignore */ }
        }
        unbindHostSettings?.()
    }
    return { ok: true }
}

/** @type {Record<string, (params: any) => Promise<any>>} */
const handlers = {
    initialize: handleInitialize,
    'event.dispatch': async params => {
        if (!initialized || !dispatcher) return { handled: false, block: false, reason: 'not_initialized' }
        return dispatcher.dispatch(params)
    },
    'config.update': handleConfigUpdate,
    status: async () => getStatus(),
    ping: async () => ({ pong: true, uptimeSeconds: Math.floor((Date.now() - startedAt) / 1000) }),
    shutdown: async () => {
        const res = await handleShutdown()
        setImmediate(() => process.exit(0))
        return res
    },
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })

rl.on('line', line => {
    const trimmed = line.trim()
    if (!trimmed) return
    /** @type {any} */
    let msg
    try {
        msg = JSON.parse(trimmed)
    } catch (error) {
        process.stderr.write(`[phi-bridge] invalid JSON frame: ${String(error)}\n`)
        return
    }

    // 处理 Python 宿主返回的响应
    if (!msg.method && msg.id !== undefined) {
        const pending = pendingRequests.get(msg.id)
        if (!pending) return
        pendingRequests.delete(msg.id)
        clearTimeout(pending.timer)
        if (msg.error) {
            pending.reject(new Error(msg.error.message || JSON.stringify(msg.error)))
        } else {
            pending.resolve(msg.result)
        }
        return
    }

    // 处理来自 Python 宿主的请求
    const handler = handlers[msg.method]
    if (!handler) {
        if (msg.id !== undefined) {
            sendFrame({ jsonrpc: '2.0', id: msg.id, error: { code: -32601, message: `Method not found: ${msg.method}` } })
        }
        return
    }

    Promise.resolve()
        .then(() => handler(msg.params || {}))
        .then(result => {
            if (msg.id !== undefined) sendFrame({ jsonrpc: '2.0', id: msg.id, result })
        })
        .catch(error => {
            const errMsg = error instanceof Error ? (error.stack || error.message) : String(error)
            if (msg.id !== undefined) {
                sendFrame({ jsonrpc: '2.0', id: msg.id, error: { code: -32000, message: errMsg } })
            } else {
                process.stderr.write(`[phi-bridge] unhandled notification error (${msg.method}): ${errMsg}\n`)
            }
        })
})

rl.on('close', async () => {
    await handleShutdown().catch(() => { })
    process.exit(0)
})

for (const signal of ['SIGINT', 'SIGTERM']) {
    process.on(signal, () => {
        handleShutdown().catch(() => { }).finally(() => process.exit(0))
    })
}

process.on('uncaughtException', error => {
    process.stderr.write(`[phi-bridge] uncaughtException: ${error?.stack || error}\n`)
})

process.on('unhandledRejection', reason => {
    process.stderr.write(`[phi-bridge] unhandledRejection: ${reason instanceof Error ? reason.stack : String(reason)}\n`)
})

// 通知宿主桥接进程已就绪并可接收 initialize 请求
sendFrame({ jsonrpc: '2.0', method: 'bridge.started', params: { pid: process.pid, nodeVersion: process.version } })
