import fs from 'node:fs'
import path from 'node:path'
import logger from '../../components/Logger.js'
import platform from '../../components/platform/index.js'
import { tempPath } from '../filesystem/path.js'
import { dealPvisTemplate } from './pvisTemplate.js'

const Renderer = platform.RendererBase

/** @typedef {import('./puppeteer.js').ScreenshotData} ScreenshotData */
/** @typedef {import('../../components/platform/types.js').PlatformHostRenderer} HostRenderer */

/**
 * AstrBot 宿主渲染器。
 * 在 Node 端使用 art-template 编译出完整本地 HTML 文件，再交由 Python 宿主
 * （Playwright 或 AstrBot 内置 html_render 兜底）截图并返回 Buffer / Buffer[]。
 */
export default class AstrBotRenderer extends Renderer {
    /** @param {any} [config] @param {string} [browserId] */
    constructor(config = {}, browserId = '0') {
        super({ id: `phi-astrbot-${browserId}`, type: 'image', render: 'screenshot' })
        this.browserId = browserId
        this.timeout = Number.isFinite(Number(config.puppeteerTimeout)) && Number(config.puppeteerTimeout) > 0
            ? Number(config.puppeteerTimeout)
            : 30000
        this.sequence = 0
        this.shutdownRequested = false
        /** @type {Set<Promise<Buffer | Buffer[] | false>>} */
        this.pending = new Set()
        /** @type {Promise<void> | null} */
        this.shutdownPromise = null
    }

    /** @returns {Promise<HostRenderer | false>} */
    async browserInit() {
        if (this.shutdownRequested) return false
        const host = await platform.getHostRenderer?.('astrbot')
        if (this.shutdownRequested) return false
        if (!host || typeof host.render !== 'function') {
            throw new Error('未找到 AstrBot 宿主渲染器，请确认插件桥接已正常初始化。')
        }
        return host
    }

    /** @param {string} name @param {ScreenshotData} [data] @returns {Promise<Buffer | Buffer[] | false>} */
    async screenshot(name, data = {}) {
        if (this.shutdownRequested) return false
        const task = this.renderWithHost(name, data)
        this.pending.add(task)
        try {
            return await task
        } finally {
            this.pending.delete(task)
        }
    }

    /** @param {string} name @param {ScreenshotData} data @returns {Promise<Buffer | Buffer[] | false>} */
    async renderWithHost(name, data) {
        const host = await this.browserInit()
        if (!host || this.shutdownRequested) return false

        const request = {
            ...data,
            saveId: `${data.saveId || name.split('/').pop()}_astrbot_${this.browserId}_${++this.sequence}`,
        }
        const file = this.dealTpl(name, request)
        if (!file) return false
        const outputFile = path.resolve(file)
        try {
            const imgType = data.multiPage ? 'jpeg' : (data.imgType || 'jpeg')
            const quality = Number(data.quality)
            const result = await host.render(name, {
                htmlFile: outputFile,
                imgType,
                quality: Number.isFinite(quality) && quality >= 1 && quality <= 100 ? Math.round(quality) : 90,
                omitBackground: Boolean(data.omitBackground && imgType !== 'jpeg'),
                multiPage: Boolean(data.multiPage),
                multiPageHeight: Math.max(1, Math.round(Number(data.multiPageHeight) || 4000)),
                timeout: Number(data.pageGotoParams?.timeout) || this.timeout,
            })
            if (!result) return false
            const images = Array.isArray(result) ? result : [result]
            if (!images.length) return false
            const buffers = images.map(image => {
                if (Buffer.isBuffer(image)) return image
                if (image instanceof Uint8Array) return Buffer.from(image)
                throw new Error('AstrBot 宿主渲染器返回了无效的截图数据，应为 Buffer 或 Buffer[]。')
            })
            if (data.path) {
                const imageFile = path.resolve(data.path)
                await fs.promises.mkdir(path.dirname(imageFile), { recursive: true })
                await fs.promises.writeFile(imageFile, buffers[0])
            }
            return data.multiPage ? buffers : buffers[0]
        } finally {
            if (!data.path || path.resolve(data.path) !== outputFile) {
                try {
                    await fs.promises.unlink(outputFile)
                } catch (/** @type {any} */ err) {
                    if (err?.code !== 'ENOENT') logger.warn('[phi-plugin] AstrBot 临时 HTML 清理失败', err)
                }
            }
        }
    }

    /** @param {string} name @param {ScreenshotData} data */
    dealTpl(name, data) {
        const baseDir = String(this.dir || path.join(tempPath, 'html'))
        fs.mkdirSync(path.join(baseDir, name), { recursive: true })
        return dealPvisTemplate(
            this,
            name,
            data,
            /** @type {(name: string, data: ScreenshotData) => string | false} */ (super.dealTpl),
        )
    }

    /** @param {string} file */
    watch(file) {
        if (this.shutdownRequested) return
        return (/** @type {((file: string) => void) | undefined} */ (super.watch))?.call(this, file)
    }

    async restart() {
        return !this.shutdownRequested
    }

    async shutdown() {
        if (this.shutdownPromise) return this.shutdownPromise
        this.shutdownRequested = true
        this.shutdownPromise = (async () => {
            await Promise.allSettled([...this.pending])
            const watchers = [...new Set(Object.values(
                /** @type {Record<string, import('chokidar').FSWatcher>} */ (this.watcher || {}),
            ))]
            this.watcher = {}
            this.html = {}
            this.htmlIdentity = {}
            this.phiTemplateIdentity = {}
            ;(/** @type {Set<string> | undefined} */ (this.phiTemplateWatchers))?.clear()
            await Promise.allSettled(watchers.map(watcher => Promise.resolve().then(() => watcher.close())))
        })()
        return this.shutdownPromise
    }

    forceShutdown() {
        this.shutdownRequested = true
    }
}
