'use strict';
const {test} = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');

function fixture({videoFrames = true, animationFrames = true, autoMask = true, badMask = false,
    noContext = false, opaqueContext = false, badDraw = false, maskUrl, profile,
    badRead = false, noMatteContext = false, videoOnly = false, noPortrait = false, noImage = false,
    alphaValues = [0, 77, 255]} = {}) {
    let nextId = 0;
    const callbacks = new Map(), animations = new Map(), images = [], states = [], operations = [], events = new Map(),
        matteCanvases = [], frameCanvases = [];
    const context = {
        globalCompositeOperation: 'source-over',
        getContextAttributes: () => ({alpha: !opaqueContext}),
        clearRect(...args) {operations.push(['clear', ...args]);},
        drawImage(...args) {
            if (badDraw) throw new Error('Synthetic lost or tainted canvas');
            operations.push(['draw', this.globalCompositeOperation, ...args]);
        }
    };
    const canvas = {width: 300, height: 150, calls: 0, style: {},
        getContext(kind, options) {this.calls++; assert.equal(kind, '2d'); assert.equal(options.alpha, true);
            assert.equal(options.desynchronized, false); return noContext ? null : context;},
        addEventListener(name, callback) {events.set(name, callback);},
        removeEventListener(name, callback) {if (events.get(name) === callback) events.delete(name);}
    };
    const portrait = {complete: true, naturalWidth: 810, naturalHeight: 1080};
    const video = {videoWidth: 540, videoHeight: 720, currentTime: 0, readyState: 2,
        muted: false, audioChanges: 0,
        requestVideoFrameCallback: videoFrames ? callback => {const id = ++nextId; callbacks.set(id, callback); return id;} : undefined,
        cancelVideoFrameCallback: videoFrames ? id => callbacks.delete(id) : undefined
    };
    class Image {
        constructor() {this.naturalWidth = 540; this.naturalHeight = 720; images.push(this);}
        set src(value) {this.url = value; if (autoMask) queueMicrotask(() => badMask ? this.onerror?.() : this.onload?.());}
        removeAttribute(name) {assert.equal(name, 'src'); this.url = '';}
    }
    const window = {Image: noImage ? undefined : Image, location: {href: 'http://127.0.0.1:8000/'},
        requestAnimationFrame: animationFrames ? callback => {const id = ++nextId; animations.set(id, callback); return id;} : undefined,
        cancelAnimationFrame: id => animations.delete(id)
    };
    const document = {baseURI: window.location.href, createElement(kind) {
        assert.equal(kind, 'canvas');
        let role = 'matte';
        const scratchContext = {globalCompositeOperation: 'source-over', reads: 0, writes: 0, sample: null,
            getContextAttributes: () => ({alpha: true}),
            clearRect(...args) {operations.push([`${role}-clear`, ...args]);},
            drawImage(...args) {operations.push([`${role}-draw`, this.globalCompositeOperation, ...args]);},
            getImageData(x, y, width, height) {
                if (badRead) throw new Error('Synthetic tainted packed video');
                this.reads++;
                const data = new Uint8ClampedArray(width * height * 4);
                for (let offset = 0; offset < data.length; offset += 4) {
                    data[offset] = data[offset + 1] = data[offset + 2] = alphaValues[offset / 4 % alphaValues.length];
                    data[offset + 3] = 255;
                }
                return {data, width, height};
            },
            putImageData(value, x, y) {
                assert.equal(x, 0); assert.equal(y, 0); this.writes++;
                this.sample = [...value.data.slice(0, 12)];
            }
        };
        const scratch = {width: 300, height: 150, calls: 0, context: scratchContext,
            getContext(kind, options) {
                this.calls++; assert.equal(kind, '2d'); assert.equal(options.alpha, true);
                role = options.willReadFrequently ? 'matte' : 'frame';
                (role === 'matte' ? matteCanvases : frameCanvases).push(this);
                return noMatteContext && role === 'matte' ? null : scratchContext;
            }
        };
        return scratch;
    }};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../frontend/js/avatar-compositor.js'), 'utf8'),
        {window, document, URL});
    const compositor = window.AvatarCompositor.create({video, canvas, portrait: noPortrait ? null : portrait,
        maskUrl, profile, videoOnly, onState: state => states.push(state)});
    return {compositor, video, canvas, portrait, context, callbacks, animations, images, states, operations, events, matteCanvases, frameCanvases,
        fire(mediaTime, id = callbacks.keys().next().value) {const callback = callbacks.get(id); assert.ok(callback); callbacks.delete(id); callback(0, {mediaTime});},
        animate(mediaTime) {video.currentTime = mediaTime; const id = animations.keys().next().value, callback = animations.get(id); animations.delete(id); callback(0);}
    };
}

test('load and portrait use a separate alpha with complete uncropped source geometry', async () => {
    const app = fixture();
    assert.equal(app.states.length, 0, 'create does not invoke a callback before its caller initializes');
    const state = await app.compositor.load();
    assert.equal(state.ready, true); assert.equal(state.local_only, true); assert.equal(state.source, 'fixed-person-alpha');
    assert.equal(app.canvas.width, 540); assert.equal(app.canvas.height, 720);
    assert.equal(app.compositor.showPortrait(), true);
    const draws = app.operations.filter(operation => operation[0] === 'frame-draw');
    assert.deepEqual(draws[0], ['frame-draw', 'source-over', app.portrait, 0, 0, 540, 720]);
    assert.deepEqual(draws[1], ['frame-draw', 'destination-in', app.images[0], 0, 0, 540, 720]);
    assert.deepEqual(app.operations.at(-1), ['draw', 'copy', app.frameCanvases[0], 0, 0, 540, 720]);
    assert.equal(app.context.globalCompositeOperation, 'source-over');
    assert.equal(app.compositor.snapshot().transparent, true); assert.equal(app.video.muted, false);
});

function dynamicProfile(extra = {}) {
    return {layout: 'rgb-alpha-side-by-side-v1', width: 540, height: 720,
        frame_count: 280, source_fps: 25, profile_id: 'teacher_video_v1', ...extra};
}

test('packed video requires an explicit approved descriptor, not just a double-width frame', async () => {
    const app = fixture(); await app.compositor.load(); app.compositor.start();
    app.video.videoWidth = 1080; app.fire(.04);
    assert.equal(app.compositor.snapshot().fallback, true);
    assert.equal(app.compositor.snapshot().source, 'fixed-person-alpha');
    assert.equal(app.matteCanvases.length, 0);
});

test('approved packed frames crop each equal-size panel and convert grayscale into real alpha', async () => {
    const app = fixture({profile: dynamicProfile()}); await app.compositor.load(); app.compositor.start();
    assert.equal(app.compositor.snapshot().mode, 'portrait', 'photo preview continues to use its fixed matte');
    app.video.videoWidth = 1080; app.fire(.04);
    const state = app.compositor.snapshot(), scratch = app.matteCanvases[0];
    assert.equal(state.mode, 'video'); assert.equal(state.transparent, true);
    assert.equal(state.packed_video, true); assert.equal(state.raw_video_safe, false);
    assert.equal(state.source, 'packed-video-alpha'); assert.equal(state.profile.layout, 'rgb-alpha-side-by-side-v1');
    assert.equal(scratch.width, 540); assert.equal(scratch.height, 720);
    assert.deepEqual(scratch.context.sample, [0, 0, 0, 0, 77, 77, 77, 77, 255, 255, 255, 255]);
    assert.deepEqual(app.operations.find(op => op[0] === 'matte-draw'),
        ['matte-draw', 'source-over', app.video, 540, 0, 540, 720, 0, 0, 540, 720]);
    const videoDraw = app.operations.find(op => op[0] === 'frame-draw' && op[2] === app.video);
    assert.deepEqual(videoDraw, ['frame-draw', 'source-over', app.video, 0, 0, 540, 720, 0, 0, 540, 720]);
    assert.deepEqual(app.operations.at(-2), ['frame-draw', 'destination-in', scratch, 0, 0, 540, 720]);
    assert.deepEqual(app.operations.at(-1), ['draw', 'copy', app.frameCanvases[0], 0, 0, 540, 720]);
    assert.equal(app.video.muted, false, 'compositing never changes audio');
});

test('packed processing reuses one matte and one atomic frame buffer only for distinct decoded frames', async () => {
    const app = fixture({profile: dynamicProfile({width: 64, height: 64})});
    await app.compositor.load(); app.compositor.start(); app.video.videoWidth = 128; app.video.videoHeight = 64;
    app.fire(.04); const count = app.operations.length;
    app.fire(.04); assert.equal(app.operations.length, count); assert.equal(app.matteCanvases[0].context.reads, 1);
    for (let i = 2; i <= 1000; i++) {app.fire(i / 25); assert.equal(app.callbacks.size, 1);}
    assert.equal(app.matteCanvases.length, 1); assert.equal(app.matteCanvases[0].calls, 1);
    assert.equal(app.frameCanvases.length, 1); assert.equal(app.frameCanvases[0].calls, 1);
    assert.equal(app.matteCanvases[0].context.reads, 1000); assert.equal(app.matteCanvases[0].context.writes, 1000);
    assert.equal(app.compositor.snapshot().frames, 1000); assert.equal(app.canvas.style.aspectRatio, '64/64');
    assert.equal(app.images.length, 1); assert.equal(app.animations.size, 0);
    app.compositor.destroy(); assert.equal(app.matteCanvases[0].width, 1); assert.equal(app.callbacks.size, 0);
    assert.equal(app.frameCanvases[0].width, 1);
});

test('packed failures hide the unsafe two-panel raw video and explicitly request a photo fallback', async () => {
    for (const options of [{badRead: true}, {noMatteContext: true}, {}]) {
        const app = fixture({...options, profile: dynamicProfile()}); await app.compositor.load(); app.compositor.start();
        app.video.videoWidth = options.badRead || options.noMatteContext ? 1080 : 1082; app.fire(.04);
        const state = app.compositor.snapshot();
        assert.equal(state.fallback, true); assert.equal(state.transparent, false);
        assert.equal(state.packed_video, true); assert.equal(state.raw_video_safe, false);
        assert.match(state.reason, /恢复照片预览/); assert.equal(state.running, false); assert.equal(app.callbacks.size, 0);
    }
});

test('invalid packed descriptors cannot allocate or load assets, and never authorise raw rendering', async () => {
    const invalid = [dynamicProfile({layout: 'rgb'}), dynamicProfile({profile_id: 'remote_avatar'}),
        dynamicProfile({width: 541}), dynamicProfile({width: 1920, height: 1920}),
        dynamicProfile({width: '540'}), dynamicProfile({frame_count: 0}), dynamicProfile({source_fps: Infinity})];
    for (const profile of invalid) {
        const app = fixture({profile}); assert.equal(app.states.length, 0);
        await assert.rejects(app.compositor.load(), /本机动态人物/);
        assert.equal(app.images.length, 0); assert.equal(app.matteCanvases.length, 0);
        assert.equal(app.compositor.snapshot().raw_video_safe, false); assert.equal(app.compositor.snapshot().fallback, true);
    }
});

test('profile updates invalidate old callbacks, detach descriptors and restore the original fixed preview', async () => {
    const app = fixture(), descriptor = dynamicProfile(); await app.compositor.load(); app.compositor.start();
    const stale = app.callbacks.values().next().value;
    assert.equal(app.compositor.setProfile(descriptor), true); assert.equal(app.callbacks.size, 0);
    descriptor.width = 64; const snapshot = app.compositor.snapshot(); snapshot.profile.height = 64;
    assert.equal(app.compositor.snapshot().profile.width, 540); assert.equal(app.compositor.snapshot().profile.height, 720);
    app.video.videoWidth = 1080; app.compositor.start(); app.fire(.04);
    const operations = app.operations.length; stale(0, {mediaTime: 50}); assert.equal(app.operations.length, operations);
    assert.equal(app.callbacks.size, 1); assert.equal(app.matteCanvases.length, 1);
    assert.equal(app.compositor.setProfile(null), true); assert.equal(app.callbacks.size, 0);
    assert.equal(app.matteCanvases[0].width, 1); assert.equal(app.compositor.snapshot().mode, 'portrait');
    assert.equal(app.compositor.snapshot().profile, null); assert.equal(app.compositor.snapshot().raw_video_safe, true);
    assert.equal(app.canvas.width, 540); assert.equal(app.canvas.height, 720);
    assert.equal(app.compositor.snapshot().source, 'fixed-person-alpha');
    app.compositor.destroy(); assert.equal(app.compositor.setProfile(dynamicProfile()), false);
});

test('profile changes during mask loading cancel stale load before a later retry', async () => {
    const app = fixture({autoMask: false}), pending = app.compositor.load();
    const rejected = assert.rejects(pending, /加载已取消/), late = app.images[0].onload;
    assert.equal(app.compositor.setProfile(dynamicProfile()), true); await rejected;
    const stateCount = app.states.length; late(); assert.equal(app.states.length, stateCount);
    const retry = app.compositor.load(); assert.equal(app.images.length, 2); app.images[1].onload(); await retry;
    assert.equal(app.compositor.snapshot().ready, true); assert.equal(app.compositor.snapshot().packed_video, true);
});

test('rejecting a changed profile cancels the prior video and can recover explicitly to photo', async () => {
    const app = fixture({profile: dynamicProfile()}); await app.compositor.load(); app.compositor.start();
    app.video.videoWidth = 1080; app.fire(.04);
    assert.equal(app.compositor.setProfile(dynamicProfile({frame_count: -1})), false);
    assert.equal(app.compositor.snapshot().fallback, true); assert.equal(app.callbacks.size, 0);
    assert.equal(app.compositor.snapshot().raw_video_safe, false);
    assert.equal(app.compositor.setProfile(null), true); assert.equal(app.compositor.snapshot().mode, 'portrait');
    assert.equal(app.compositor.snapshot().raw_video_safe, true);
});

test('real video frame callbacks draw each distinct media time and retain one pending callback', async () => {
    const app = fixture(); await app.compositor.load(); assert.equal(app.compositor.start(), true);
    assert.equal(app.compositor.snapshot().mode, 'portrait'); assert.equal(app.callbacks.size, 1);
    app.fire(1); assert.equal(app.compositor.snapshot().mode, 'video'); assert.equal(app.compositor.snapshot().frames, 1);
    const draws = app.operations.length;
    app.fire(1); assert.equal(app.operations.length, draws); assert.equal(app.compositor.snapshot().frames, 1);
    for (let i = 2; i <= 1000; i++) {app.fire(i / 20 + 1); assert.equal(app.callbacks.size, 1);}
    assert.equal(app.images.length, 1); assert.equal(app.canvas.calls, 1); assert.equal(app.animations.size, 0);
    assert.equal(app.compositor.snapshot().frames, 1000);
    app.compositor.stop(); assert.equal(app.callbacks.size, 0); assert.equal(app.compositor.snapshot().mode, 'portrait');
    assert.equal(app.compositor.snapshot().running, false); assert.equal(app.video.muted, false);
});

test('late cancelled video callbacks cannot draw or overwrite the new generations callback handle', async () => {
    const app = fixture(); await app.compositor.load(); app.compositor.start();
    const stale = app.callbacks.values().next().value;
    app.compositor.stop({portrait: false}); app.compositor.start();
    const operations = app.operations.length, states = app.states.length;
    stale(0, {mediaTime: 55});
    assert.equal(app.operations.length, operations); assert.equal(app.states.length, states);
    assert.equal(app.callbacks.size, 1);
    app.compositor.destroy(); assert.equal(app.callbacks.size, 0); assert.equal(app.events.size, 0);
    assert.equal(app.canvas.width, 1); assert.equal(app.canvas.height, 1);
    assert.equal(app.compositor.snapshot().mode, 'destroyed'); assert.equal(app.compositor.snapshot().transparent, false);
    stale(0, {mediaTime: 56}); assert.equal(app.compositor.snapshot().frames, 0);
    assert.equal(app.compositor.start(), false); assert.equal(app.compositor.showPortrait(), false);
});

test('animation compatibility path follows the media clock without inventing portrait motion', async () => {
    const app = fixture({videoFrames: false}); await app.compositor.load(); app.compositor.start();
    app.animate(2); const count = app.operations.length;
    app.animate(2); assert.equal(app.operations.length, count); assert.equal(app.compositor.snapshot().frames, 1);
    app.animate(2.04); assert.equal(app.compositor.snapshot().frames, 2); assert.equal(app.animations.size, 1);
    app.compositor.stop(); assert.equal(app.animations.size, 0);
});

test('canvas and alpha load failures explicitly request the original gray background fallback', async () => {
    for (const options of [{noContext: true}, {opaqueContext: true}, {badMask: true}]) {
        const app = fixture(options); await assert.rejects(app.compositor.load(), /原图灰底/);
        const state = app.compositor.snapshot(); assert.equal(state.fallback, true); assert.equal(state.transparent, false);
        assert.equal(state.running, false); assert.ok(state.reason); assert.equal(app.callbacks.size, 0);
        app.compositor.stop(); assert.equal(app.compositor.snapshot().fallback, true);
        assert.equal(app.compositor.snapshot().reason, state.reason);
        app.compositor.destroy();
    }
    const drawing = fixture({badDraw: true}); await drawing.compositor.load();
    assert.equal(drawing.compositor.start(), false); assert.equal(drawing.compositor.snapshot().fallback, true);
    assert.match(drawing.compositor.snapshot().reason, /无法绘制/); assert.equal(drawing.callbacks.size, 0);
});

test('a remote mask URL is rejected before any image request can be issued', async () => {
    const app = fixture({maskUrl: 'https://unrelated.example/person.png'});
    await assert.rejects(app.compositor.load(), /当前本机网站/);
    assert.equal(app.images.length, 0); assert.equal(app.compositor.snapshot().fallback, true);
});

test('a changed RTC frame size fails visibly instead of cropping or shifting the fixed alpha', async () => {
    const app = fixture(); await app.compositor.load(); app.compositor.start();
    app.video.videoWidth = 640; app.video.videoHeight = 480; app.fire(.04);
    assert.equal(app.compositor.snapshot().fallback, true); assert.match(app.compositor.snapshot().reason, /尺寸不匹配/);
    assert.equal(app.compositor.snapshot().frames, 0); assert.equal(app.callbacks.size, 0);
});

test('closing or stopping during mask decode rejects the pending load and suppresses late state', async () => {
    for (const method of ['destroy', 'stop']) {
        const app = fixture({autoMask: false}), pending = app.compositor.load();
        const failed = assert.rejects(pending, /加载已取消/), late = app.images[0].onload;
        app.compositor[method](); const states = app.states.length;
        await failed; late();
        assert.equal(app.states.length, states); assert.equal(app.compositor.snapshot().ready, false);
        assert.equal(app.images[0].url, '');
    }
});

test('context loss cancels frame work, shows the explicit fallback and releases listeners on close', async () => {
    const app = fixture(); await app.compositor.load(); app.compositor.start();
    let prevented = false; app.events.get('contextlost')({preventDefault() {prevented = true;}});
    assert.equal(prevented, true); assert.equal(app.callbacks.size, 0);
    assert.equal(app.compositor.snapshot().fallback, true); assert.equal(app.compositor.snapshot().ready, false);
    assert.match(app.compositor.snapshot().reason, /画布已中断/);
    app.compositor.destroy(); assert.equal(app.events.size, 0);
});

test('lack of both real frame scheduling mechanisms is reported and leaves no running loop', async () => {
    const app = fixture({videoFrames: false, animationFrames: false}); await app.compositor.load();
    assert.equal(app.compositor.start(), false); assert.equal(app.compositor.snapshot().fallback, true);
    assert.equal(app.compositor.snapshot().running, false); assert.match(app.compositor.snapshot().reason, /真实人物视频帧/);
});

test('video-only mode initializes without requesting the removed portrait or mask', async () => {
    const app = fixture({videoOnly: true, noPortrait: true, noImage: true,
        maskUrl: 'https://unrelated.example/unused-mask.png'});
    const state = await app.compositor.load();
    assert.equal(state.ready, true); assert.equal(state.mode, 'empty');
    assert.equal(state.video_only, true); assert.equal(state.raw_video_safe, false);
    assert.equal(state.source, 'packed-video-alpha'); assert.equal(state.transparent, false);
    assert.equal(app.images.length, 0); assert.equal(app.frameCanvases.length, 0);
    assert.equal(app.compositor.showPortrait(), false); assert.equal(app.compositor.start(), false);
    assert.equal(app.callbacks.size, 0); assert.equal(app.compositor.snapshot().mode, 'empty');
    assert.ok(app.operations.every(op => op[0] !== 'draw'), 'no removed image or unverified raw frame is drawn');
});

test('video-only mode waits for a verified packed real frame instead of painting a photo preview', async () => {
    const app = fixture({videoOnly: true, noPortrait: true, noImage: true});
    await app.compositor.load();
    assert.equal(app.compositor.setProfile(dynamicProfile()), true);
    assert.equal(app.compositor.start(), true);
    assert.equal(app.compositor.snapshot().mode, 'empty'); assert.equal(app.callbacks.size, 1);
    assert.equal(app.images.length, 0); assert.equal(app.frameCanvases.length, 0);
    app.video.videoWidth = 1080; app.fire(.04);
    assert.equal(app.compositor.snapshot().mode, 'video'); assert.equal(app.compositor.snapshot().transparent, true);
    assert.equal(app.matteCanvases.length, 1); assert.equal(app.frameCanvases.length, 1);
    assert.deepEqual(app.operations.at(-1), ['draw', 'copy', app.frameCanvases[0], 0, 0, 540, 720]);
    assert.equal(app.video.muted, false, 'compositing never starts or changes classroom audio');
});

test('visible packed presentation is one atomic masked copy per frame without intermediate background pixels', async () => {
    const app = fixture({videoOnly: true, profile: dynamicProfile(), noPortrait: true});
    await app.compositor.load(); app.compositor.start(); app.video.videoWidth = 1080;
    for (let frame = 1; frame <= 5; frame++) app.fire(frame / 25);
    const visible = app.operations.filter(op => ['draw', 'clear'].includes(op[0]));
    assert.equal(visible.length, 5);
    assert.ok(visible.every(op => op[0] === 'draw' && op[1] === 'copy' && op[2] === app.frameCanvases[0]),
        'neither unmasked RGB, alpha panels nor an intermediate clear reaches the displayed canvas');
    const commits = app.operations.flatMap((op, index) => op[0] === 'draw' ? [index] : []);
    for (const index of commits) assert.deepEqual(app.operations[index - 1],
        ['frame-draw', 'destination-in', app.matteCanvases[0], 0, 0, 540, 720]);
    assert.equal(app.states.filter(state => state.mode === 'video').length, 1,
        'successful frames do not cause per-frame UI mode toggles');
});

test('a short missing or repeated real frame retains the current transparent video without a background swap', async () => {
    const app = fixture({videoOnly: true, profile: dynamicProfile()});
    await app.compositor.load(); app.compositor.start(); app.video.videoWidth = 1080; app.fire(.04);
    const painted = app.operations.length, published = app.states.length;
    app.fire(.04);
    app.video.videoWidth = 0; app.video.videoHeight = 0; app.fire(.08);
    assert.equal(app.operations.length, painted); assert.equal(app.states.length, published);
    assert.equal(app.compositor.snapshot().mode, 'video'); assert.equal(app.compositor.snapshot().frames, 1);
    app.video.videoWidth = 1080; app.video.videoHeight = 720; app.fire(.12);
    assert.equal(app.compositor.snapshot().frames, 2); assert.equal(app.images.length, 0);
});

test('disconnecting a video-only profile clears the frame, cancels late callbacks and never restores an old image', async () => {
    for (const reset of ['stop', 'profile']) {
        const app = fixture({videoOnly: true, profile: dynamicProfile()});
        await app.compositor.load(); app.compositor.start(); app.video.videoWidth = 1080; app.fire(.04);
        const stale = app.callbacks.values().next().value;
        if (reset === 'profile') app.compositor.setProfile(null); else app.compositor.stop();
        assert.equal(app.callbacks.size, 0); assert.equal(app.compositor.snapshot().mode, 'empty');
        assert.equal(app.compositor.snapshot().frames, 0); assert.equal(app.compositor.snapshot().transparent, false);
        assert.equal(app.compositor.snapshot().raw_video_safe, false); assert.equal(app.operations.at(-1)[0], 'clear');
        const operations = app.operations.length, states = app.states.length;
        stale(0, {mediaTime: 50});
        assert.equal(app.operations.length, operations); assert.equal(app.states.length, states);
        assert.equal(app.images.length, 0);
        app.compositor.destroy(); assert.equal(app.frameCanvases[0].width, 1); assert.equal(app.matteCanvases[0].width, 1);
    }
});

test('video-only decoding failures leave a neutral state and never authorize packed raw or removed-photo rendering', async () => {
    for (const options of [{badRead: true}, {noMatteContext: true}, {}]) {
        const app = fixture({...options, videoOnly: true, profile: dynamicProfile(), noPortrait: true});
        await app.compositor.load(); app.compositor.start();
        app.video.videoWidth = options.badRead || options.noMatteContext ? 1080 : 1082; app.fire(.04);
        const state = app.compositor.snapshot();
        assert.equal(state.fallback, true); assert.equal(state.raw_video_safe, false); assert.equal(state.transparent, false);
        assert.match(state.reason, /重新连接/); assert.doesNotMatch(state.reason, /照片|原图/);
        assert.equal(app.images.length, 0); assert.equal(app.callbacks.size, 0);
    }
});

test('invalid video-only profiles fail before loading any image and stay invalid when start is retried', async () => {
    const initial = fixture({videoOnly: true, profile: dynamicProfile({layout: 'rgb'})});
    await assert.rejects(initial.compositor.load(), error => /重新连接/.test(error.message) && !/照片/.test(error.message));
    assert.equal(initial.images.length, 0);
    const app = fixture({videoOnly: true, noPortrait: true}); await app.compositor.load();
    assert.equal(app.compositor.setProfile(dynamicProfile({layout: 'rgb'})), false);
    assert.equal(app.compositor.start(), false);
    assert.equal(app.compositor.snapshot().fallback, true); assert.equal(app.compositor.snapshot().raw_video_safe, false);
    assert.match(app.compositor.snapshot().reason, /重新连接/); assert.doesNotMatch(app.compositor.snapshot().reason, /照片/);
    assert.equal(app.images.length, 0); assert.equal(app.frameCanvases.length, 0);
    assert.equal(app.compositor.setProfile(dynamicProfile()), true); assert.equal(app.compositor.start(), true);
});

test('closing a video-only compositor suppresses queued real frames and releases both buffers', async () => {
    const app = fixture({videoOnly: true, profile: dynamicProfile()});
    await app.compositor.load(); app.compositor.start(); app.video.videoWidth = 1080; app.fire(.04);
    const stale = app.callbacks.values().next().value;
    app.compositor.destroy(); const operations = app.operations.length, states = app.states.length;
    stale(0, {mediaTime: 50});
    assert.equal(app.operations.length, operations); assert.equal(app.states.length, states);
    assert.equal(app.callbacks.size, 0); assert.equal(app.canvas.width, 1);
    assert.equal(app.frameCanvases[0].width, 1); assert.equal(app.matteCanvases[0].width, 1);
    assert.equal(app.compositor.snapshot().mode, 'destroyed'); assert.equal(app.compositor.snapshot().video_only, true);
    assert.equal(app.compositor.snapshot().raw_video_safe, false);
});
