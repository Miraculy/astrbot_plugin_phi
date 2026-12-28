import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { detectEnvironment } from '../components/platform/environment.js'
import AstrBotRedis from '../components/platform/astrbotRedis.js'
import {
    createAstrBotAdapter,
    createAstrBotDispatcher,
    serializeAstrBotMessage,
} from '../components/platform/astrbot.js'

const PNG_1X1 = Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2dIAAAAASUVORK5CYII=',
    'base64',
)

test('detectEnvironment recognizes AstrBot bridge environment variable', () => {
    assert.equal(detectEnvironment(undefined, { ASTRBOT_PHI_BRIDGE: '1' }), 'astrbot')
    assert.equal(detectEnvironment(undefined, { ASTRBOT_PHI_BRIDGE: '' }), 'yunzai')
})

test('AstrBotRedis persists key-value and sorted sets across reloads', async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'phi-astr-redis-'))
    const storePath = path.join(tmpDir, 'redis_store.json')
    try {
        const redis1 = new AstrBotRedis({ filePath: storePath, flushDelayMs: 0 })
        await redis1.set('phi:user:1', 'token_abc')
        await redis1.set('phi:temp:1', 'ephemeral', { PX: 1 })
        await redis1.zAdd('phi:rks', { score: -15.5, value: 'u1' })
        await redis1.zAdd('phi:rks', { score: -16.2, value: 'u2' })
        await redis1.close()

        await new Promise(resolve => setTimeout(resolve, 10))
        const redis2 = new AstrBotRedis({ filePath: storePath, flushDelayMs: 0 })
        assert.equal(await redis2.get('phi:user:1'), 'token_abc')
        assert.equal(await redis2.get('phi:temp:1'), null)
        assert.deepEqual(await redis2.zRange('phi:rks', 0, 10), ['u2', 'u1'])
        assert.equal(await redis2.zRank('phi:rks', 'u2'), 0)
        assert.equal(await redis2.zCard('phi:rks'), 2)
        await redis2.close()
    } finally {
        fs.rmSync(tmpDir, { recursive: true, force: true })
    }
})

test('serializeAstrBotMessage serializes text, at, URL image, and Buffer image to temp file', () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'phi-astr-out-'))
    try {
        const segments = serializeAstrBotMessage(
            [
                { __phiSegment: true, type: 'at', userId: '10001' },
                ' hello ',
                { __phiSegment: true, type: 'image', data: PNG_1X1 },
                { __phiSegment: true, type: 'image', data: 'https://example.com/a.png' },
            ],
            tmpDir,
        )
        assert.equal(segments.length, 4)
        assert.deepEqual(segments[0], { type: 'at', userId: '10001' })
        assert.deepEqual(segments[1], { type: 'text', text: ' hello ' })
        assert.equal(segments[2].type, 'image')
        assert.equal(segments[2].temp, true)
        assert.equal(fs.existsSync(segments[2].path), true)
        assert.ok(segments[2].path.endsWith('.png'))
        assert.deepEqual(segments[3], { type: 'image', url: 'https://example.com/a.png' })
    } finally {
        fs.rmSync(tmpDir, { recursive: true, force: true })
    }
})

test('AstrBot dispatcher handles prefixed commands, stripped wake commands, contexts, and passive listeners', async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'phi-astr-dispatch-'))
    /** @type {Array<{ method: string, params: any }>} */
    const rpcCalls = []
    const rpc = {
        /** @param {string} method @param {any} params */
        async request(method, params) {
            rpcCalls.push({ method, params })
            if (method === 'host.reply') return { ok: true, messageIds: ['m1'] }
            return true
        },
        /** @param {string} method @param {any} params */
        notify(method, params) {
            rpcCalls.push({ method, params })
        },
    }

    const adapter = createAstrBotAdapter(rpc, {
        dataDir: tmpDir,
        tempDir: path.join(tmpDir, 'temp'),
        renderBackend: 'playwright',
        hasPlaywright: true,
    })

    let gameActive = false
    /** @type {string[]} */
    const eventsSeen = []

    class DemoApp extends adapter.PluginBase {
        constructor() {
            super({
                name: 'demo',
                priority: 100,
                rule: [
                    { reg: '^[#/]phi\\s*ping$', fnc: 'ping' },
                    { reg: '^[#/]phi\\s*ask$', fnc: 'ask' },
                    { reg: '^[#/]phi\\s*admin$', fnc: 'adminOnly', permission: 'master' },
                    { reg: '^.*$', fnc: 'passive' },
                ],
            })
        }

        /** @param {any} e */
        async ping(e) {
            eventsSeen.push(`ping:${e.msg}`)
            await e.reply('pong')
            return true
        }

        /** @param {any} e */
        async ask(e) {
            eventsSeen.push('ask')
            this.setContext?.('onAnswer', false, 30, 'timeout')
            await e.reply('reply a number')
            return true
        }

        /** @param {any} e */
        async onAnswer(e) {
            eventsSeen.push(`answer:${e.msg}`)
            this.finish?.('onAnswer', false)
            await e.reply(`got ${e.msg}`)
            return true
        }

        /** @param {any} e */
        async adminOnly(e) {
            eventsSeen.push('admin')
            await e.reply('ok')
            return true
        }

        /** @param {any} e */
        async passive(e) {
            if (!gameActive) return false
            eventsSeen.push(`guess:${e.msg}`)
            await e.reply('correct')
            return true
        }
    }

    try {
        const dispatcher = createAstrBotDispatcher({ demo: DemoApp }, adapter)

        // 1. Standard prefixed command
        const r1 = await dispatcher.dispatch({
            eventId: 'e1',
            userId: 'u1',
            groupId: 'g1',
            isPrivate: false,
            rawMsg: '#phi ping',
            strippedMsg: '#phi ping',
        })
        assert.equal(r1.handled, true)
        assert.equal(r1.block, true)
        assert.equal(eventsSeen.at(-1), 'ping:#phi ping')

        // 2. Wake-prefix stripped command (`phi ping` with isWake: true)
        const r2 = await dispatcher.dispatch({
            eventId: 'e2',
            userId: 'u1',
            groupId: 'g1',
            isPrivate: false,
            rawMsg: 'phi ping',
            strippedMsg: 'phi ping',
            isWake: true,
        })
        assert.equal(r2.handled, true)
        assert.equal(eventsSeen.at(-1), 'ping:/phi ping')

        // 3. Multi-turn context
        await dispatcher.dispatch({
            eventId: 'e3',
            userId: 'u1',
            groupId: 'g1',
            isPrivate: false,
            rawMsg: '/phi ask',
            strippedMsg: 'phi ask',
        })
        assert.equal(adapter.getActiveContextCount(), 1)
        const r3 = await dispatcher.dispatch({
            eventId: 'e4',
            userId: 'u1',
            groupId: 'g1',
            isPrivate: false,
            rawMsg: '42',
            strippedMsg: '42',
        })
        assert.equal(r3.handled, true)
        assert.equal(eventsSeen.at(-1), 'answer:42')
        assert.equal(adapter.getActiveContextCount(), 0)

        // 4. Permission gate
        const rAdminDenied = await dispatcher.dispatch({
            eventId: 'e5',
            userId: 'u1',
            groupId: 'g1',
            isPrivate: false,
            isMaster: false,
            rawMsg: '/phi admin',
            strippedMsg: 'phi admin',
        })
        assert.equal(rAdminDenied.handled, false)

        const rAdminOk = await dispatcher.dispatch({
            eventId: 'e6',
            userId: 'u1',
            groupId: 'g1',
            isPrivate: false,
            isMaster: true,
            rawMsg: '/phi admin',
            strippedMsg: 'phi admin',
        })
        assert.equal(rAdminOk.handled, true)

        // 5. Passive listener inactive vs active
        const rInactive = await dispatcher.dispatch({
            eventId: 'e7',
            userId: 'u1',
            groupId: 'g1',
            isPrivate: false,
            rawMsg: 'normal chat',
            strippedMsg: 'normal chat',
        })
        assert.equal(rInactive.handled, false)

        gameActive = true
        const rActive = await dispatcher.dispatch({
            eventId: 'e8',
            userId: 'u1',
            groupId: 'g1',
            isPrivate: false,
            rawMsg: 'Igallta',
            strippedMsg: 'Igallta',
        })
        assert.equal(rActive.handled, true)
        assert.equal(eventsSeen.at(-1), 'guess:Igallta')

        dispatcher.stop()
        await adapter.close()
    } finally {
        fs.rmSync(tmpDir, { recursive: true, force: true })
    }
})

test('AstrBot sendWithAt suppresses At segment on qq_official platform', async () => {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'phi-astr-qqofficial-'))
    /** @type {any[]} */
    const sent = []
    const rpc = {
        /** @param {string} method @param {any} params */
        async request(method, params) {
            if (method === 'host.reply') sent.push(params)
            return { ok: true, messageIds: [] }
        },
        notify() {},
    }
    const adapter = createAstrBotAdapter(rpc, { dataDir: tmpDir, tempDir: path.join(tmpDir, 'temp') })
    try {
        const qqEvent = adapter.fromAstrBotEvent({
            eventId: 'q1',
            platform: 'qq_official',
            userId: '2D87E8B9407E41FE235F1042C3079BA4',
            groupId: 'G1',
            isPrivate: false,
            rawMsg: '/phi info',
        })
        await adapter.sendWithAt(qqEvent, 'hello')
        assert.equal(sent.length, 1)
        assert.deepEqual(sent[0].segments, [{ type: 'text', text: 'hello' }])

        const obEvent = adapter.fromAstrBotEvent({
            eventId: 'q2',
            platform: 'aiocqhttp',
            userId: '10001',
            groupId: 'G1',
            isPrivate: false,
            rawMsg: '/phi info',
        })
        await adapter.sendWithAt(obEvent, 'hello')
        assert.equal(sent.length, 2)
        assert.deepEqual(sent[1].segments, [
            { type: 'at', userId: '10001' },
            { type: 'text', text: ' hello' },
        ])
        await adapter.close()
    } finally {
        fs.rmSync(tmpDir, { recursive: true, force: true })
    }
})
