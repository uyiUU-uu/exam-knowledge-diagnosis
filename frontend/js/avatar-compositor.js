/* Local photo matte or authenticated packed per-frame matte on real RTC frames. */
(() => {
    'use strict';

    function normaliseProfile(value) {
        if (value === null || value === undefined) return null;
        if (typeof value !== 'object' || Array.isArray(value) ||
            value.layout !== 'rgb-alpha-side-by-side-v1' || value.profile_id !== 'teacher_video_v1')
            throw new Error('本机动态人物描述不受支持，已停止视频并恢复照片预览。');
        const {width, height, frame_count, source_fps} = value;
        if (!Number.isSafeInteger(width) || !Number.isSafeInteger(height) ||
            width < 64 || height < 64 || width > 1920 || height > 1920 ||
            width % 2 || height % 2 || width * height > 1048576 ||
            !Number.isSafeInteger(frame_count) || frame_count < 1 || frame_count > 18000 ||
            !Number.isFinite(source_fps) || source_fps < 1 || source_fps > 60)
            throw new Error('本机动态人物尺寸或时序无效，已停止视频并恢复照片预览。');
        // A detached whitelist copy cannot be changed by a later health/offer
        // update. Geometry alone never opts a remote frame into packed decoding.
        return Object.freeze({layout: value.layout, width, height, frame_count, source_fps,
            profile_id: value.profile_id});
    }

    function create({video, canvas, portrait, maskUrl = 'assets/teacher-person-alpha.png', profile: initialProfile = null,
        videoOnly = false,
        onState = () => {}}) {
        videoOnly = videoOnly === true;
        let context = null, mask = null, loading = null, cancelLoad = null;
        let profile = null, profileError = '', packedRequested = initialProfile !== null && initialProfile !== undefined;
        let matteCanvas = null, matteContext = null, maskWidth = 0, maskHeight = 0;
        let frameCanvas = null, frameContext = null;
        try {profile = normaliseProfile(initialProfile);} catch (error) {profileError = error.message;}
        let ready = false, running = false, destroyed = false, generation = 0;
        let mode = 'empty', reason = '', frames = 0, width = 0, height = 0;
        let frameCallback = null, animationCallback = null, lastMediaTime = null;
        const snapshot = () => ({ready, running, mode, transparent: ready && ['portrait', 'video'].includes(mode),
            fallback: mode === 'fallback', reason, frames, width, height, local_only: true,
            source: videoOnly || packedRequested ? 'packed-video-alpha' : 'fixed-person-alpha', generation,
            packed_video: packedRequested, raw_video_safe: !videoOnly && !packedRequested, video_only: videoOnly,
            profile: profile ? {...profile} : null});
        const publish = () => onState(snapshot());
        const modeMessage = message => videoOnly ? message
            .replace(/已停止视频并恢复照片预览。/g, '已停止视频，请重新连接。')
            .replace(/暂时显示原图灰底。/g, '请重新连接动态数字人。') : message;

        function cancelFrames() {
            generation++;
            if (frameCallback !== null) video?.cancelVideoFrameCallback?.(frameCallback);
            if (animationCallback !== null) window.cancelAnimationFrame?.(animationCallback);
            frameCallback = animationCallback = null;
            running = false;
            lastMediaTime = null;
        }
        function clearCanvas() {
            if (!context) return;
            try {
                context.globalCompositeOperation = 'source-over';
                context.clearRect(0, 0, canvas.width, canvas.height);
            } catch (_) { /* A lost context has no pixels to clear. */ }
        }
        function releaseMatte() {
            if (matteCanvas) {matteCanvas.width = 1; matteCanvas.height = 1;}
            matteCanvas = matteContext = null;
            if (frameCanvas) {frameCanvas.width = 1; frameCanvas.height = 1;}
            frameCanvas = frameContext = null;
        }
        function prepareFrame(nextWidth, nextHeight) {
            if (!frameCanvas) {
                if (!document.createElement) throw new Error('No local frame canvas');
                frameCanvas = document.createElement('canvas');
                frameContext = frameCanvas.getContext('2d', {alpha: true});
                if (!frameContext || frameContext.getContextAttributes?.().alpha === false)
                    throw new Error('No transparent local frame context');
            }
            if (frameCanvas.width !== nextWidth || frameCanvas.height !== nextHeight) {
                frameCanvas.width = nextWidth; frameCanvas.height = nextHeight;
            }
            frameContext.globalCompositeOperation = 'source-over';
            frameContext.clearRect(0, 0, nextWidth, nextHeight);
            return frameContext;
        }
        function commitFrame() {
            // Only the fully matted frame reaches the visible canvas. A single
            // copy also replaces old transparent pixels without an intermediate
            // clear/opaque-RGB scanout that can flash the recording background.
            context.globalCompositeOperation = 'copy';
            try {context.drawImage(frameCanvas, 0, 0, width, height);}
            finally {context.globalCompositeOperation = 'source-over';}
        }
        function sizeCanvas(nextWidth, nextHeight) {
            if (canvas.width !== nextWidth || canvas.height !== nextHeight) {
                canvas.width = nextWidth; canvas.height = nextHeight;
            }
            width = nextWidth; height = nextHeight;
            // The code-native canvas is not stretched to the portrait's 3:4
            // framing if a future approved local profile has another aspect.
            if (canvas.style) canvas.style.aspectRatio = `${width}/${height}`;
        }
        function fallback(message) {
            cancelFrames();
            clearCanvas();
            mode = 'fallback';
            reason = message || (packedRequested ? '动态人物透明合成失败，已停止视频并恢复照片预览。' :
                '透明人物合成失败，暂时显示原图灰底。');
            reason = modeMessage(reason);
            publish();
            return false;
        }
        function dimensions(source) {
            return [source?.videoWidth || source?.naturalWidth || 0, source?.videoHeight || source?.naturalHeight || 0];
        }
        function drawPacked(source, sourceWidth, sourceHeight) {
            if (sourceWidth !== profile.width * 2 || sourceHeight !== profile.height)
                return fallback('动态人物帧与已验证描述尺寸不匹配，已停止视频并恢复照片预览。');
            try {
                if (!matteCanvas) {
                    if (!document.createElement) throw new Error('No local scratch canvas');
                    matteCanvas = document.createElement('canvas');
                    matteCanvas.width = profile.width; matteCanvas.height = profile.height;
                    matteContext = matteCanvas.getContext('2d', {alpha: true, willReadFrequently: true});
                    if (!matteContext || matteContext.getContextAttributes?.().alpha === false)
                        throw new Error('No transparent local scratch context');
                }
                sizeCanvas(profile.width, profile.height);
                matteContext.globalCompositeOperation = 'source-over';
                matteContext.clearRect(0, 0, width, height);
                // H.264 carries RGB on the left and an equal-size grayscale
                // alpha on the right. Convert just this decoded mask frame to
                // canvas alpha; there is one reusable scratch canvas, no queue.
                matteContext.drawImage(source, width, 0, width, height, 0, 0, width, height);
                const matte = matteContext.getImageData(0, 0, width, height);
                if (matte.data.length !== width * height * 4) throw new Error('Truncated mask readback');
                for (let pixel = 0; pixel < matte.data.length; pixel += 4) matte.data[pixel + 3] = matte.data[pixel];
                matteContext.putImageData(matte, 0, 0);
                const frame = prepareFrame(width, height);
                frame.drawImage(source, 0, 0, width, height, 0, 0, width, height);
                frame.globalCompositeOperation = 'destination-in';
                frame.drawImage(matteCanvas, 0, 0, width, height);
                frame.globalCompositeOperation = 'source-over';
                commitFrame();
                return true;
            } catch (_) {
                return fallback('浏览器无法解码动态人物透明帧，已停止视频并恢复照片预览。');
            }
        }
        function draw(source, videoFrame = false) {
            if (!ready || destroyed || !context) return false;
            const [sourceWidth, sourceHeight] = dimensions(source);
            if (!sourceWidth || !sourceHeight) return false;
            if (videoFrame && profile) return drawPacked(source, sourceWidth, sourceHeight);
            if (videoFrame && packedRequested) return fallback(profileError);
            if (videoOnly || !mask) return false;
            sizeCanvas(maskWidth, maskHeight);
            // The original photo is larger than the prepared RTC frame, but has
            // the same aspect. A changed frame geometry must not shift the matte.
            if ((videoFrame && (sourceWidth !== width || sourceHeight !== height)) ||
                Math.abs(sourceWidth / sourceHeight - width / height) > 0.001) {
                return fallback('人物帧与本机透明遮罩尺寸不匹配，暂时显示原图灰底。');
            }
            try {
                const frame = prepareFrame(width, height);
                frame.drawImage(source, 0, 0, width, height);
                frame.globalCompositeOperation = 'destination-in';
                frame.drawImage(mask, 0, 0, width, height);
                frame.globalCompositeOperation = 'source-over';
                commitFrame();
                return true;
            } catch (_) {
                return fallback('浏览器无法绘制透明人物，暂时显示原图灰底。');
            }
        }
        function waitPortrait(ticket) {
            if (portrait?.complete && portrait?.naturalWidth) return Promise.resolve();
            if (!portrait?.addEventListener) return Promise.reject(new Error('人物原图无法读取，暂时显示原图灰底。'));
            return new Promise((resolve, reject) => {
                const cleanup = () => {
                    portrait.removeEventListener('load', loaded);
                    portrait.removeEventListener('error', failed);
                    if (cancelLoad === cancelled) cancelLoad = null;
                };
                const loaded = () => {
                    cleanup();
                    if (destroyed || ticket !== generation) reject(new Error('透明人物加载已取消。'));
                    else if (!portrait.naturalWidth) reject(new Error('人物原图无法读取，暂时显示原图灰底。'));
                    else resolve();
                };
                const failed = () => {cleanup(); reject(new Error('人物原图无法读取，暂时显示原图灰底。'));};
                const cancelled = () => {cleanup(); reject(new Error('透明人物加载已取消。'));};
                cancelLoad = cancelled;
                portrait.addEventListener('load', loaded);
                portrait.addEventListener('error', failed);
                // A cached image may complete between the initial test and listeners.
                if (portrait.complete) loaded();
            });
        }
        function loadMask(ticket) {
            return new Promise((resolve, reject) => {
                const candidate = new window.Image();
                const cleanup = () => {
                    candidate.onload = candidate.onerror = null;
                    if (cancelLoad === cancelled) cancelLoad = null;
                };
                const cancelled = () => {cleanup(); candidate.removeAttribute?.('src'); reject(new Error('透明人物加载已取消。'));};
                cancelLoad = cancelled;
                candidate.onload = () => {
                    cleanup();
                    if (destroyed || ticket !== generation) return reject(new Error('透明人物加载已取消。'));
                    if (!candidate.naturalWidth || !candidate.naturalHeight) return reject(new Error('本机人物遮罩无效，暂时显示原图灰底。'));
                    resolve(candidate);
                };
                candidate.onerror = () => {cleanup(); reject(new Error('本机人物遮罩无法读取，暂时显示原图灰底。'));};
                candidate.src = maskUrl;
            });
        }
        async function load() {
            if (destroyed) throw new Error('透明人物组件已关闭。');
            if (ready) return snapshot();
            if (loading) return loading;
            const ticket = generation;
            loading = (async () => {
                try {
                    if (profileError) throw new Error(profileError);
                    if (!canvas?.getContext || !video)
                        throw new Error('当前浏览器不支持透明人物，暂时显示原图灰底。');
                    // Keep presentation synchronized: an intermediate canvas
                    // operation must never scan out an unmasked recording.
                    context = canvas.getContext('2d', {alpha: true, desynchronized: false});
                    if (!context || context.getContextAttributes?.().alpha === false)
                        throw new Error('浏览器透明画布不可用，暂时显示原图灰底。');
                    if (videoOnly) {
                        if (profile) sizeCanvas(profile.width, profile.height);
                        ready = true; mode = 'empty'; reason = '';
                        publish();
                        return snapshot();
                    }
                    const base = window.location?.href || document.baseURI;
                    const url = new URL(maskUrl, base);
                    if (url.origin !== new URL(base).origin || !['http:', 'https:'].includes(url.protocol))
                        throw new Error('人物遮罩必须来自当前本机网站，暂时显示原图灰底。');
                    if (!portrait || !window.Image)
                        throw new Error('当前浏览器不支持透明人物，暂时显示原图灰底。');
                    const candidate = await loadMask(ticket);
                    await waitPortrait(ticket);
                    if (destroyed || ticket !== generation) throw new Error('透明人物加载已取消。');
                    mask = candidate;
                    maskWidth = mask.naturalWidth; maskHeight = mask.naturalHeight;
                    sizeCanvas(maskWidth, maskHeight);
                    ready = true; mode = 'empty'; reason = '';
                    publish();
                    return snapshot();
                } catch (error) {
                    if (!destroyed && ticket === generation) {
                        ready = false; mask = null;
                        fallback(error.message);
                    }
                    if (videoOnly && error.message !== modeMessage(error.message))
                        throw new Error(modeMessage(error.message));
                    throw error;
                }
            })();
            const pending = loading;
            try {return await pending;}
            finally {if (loading === pending) loading = null;}
        }
        function showPortrait() {
            if (destroyed) return false;
            cancelFrames();
            if (videoOnly) {clearCanvas(); mode = 'empty'; reason = ''; publish(); return false;}
            if (!ready) return fallback('本机透明人物尚未就绪，暂时显示原图灰底。');
            if (!draw(portrait)) return false;
            mode = 'portrait'; reason = ''; publish();
            return true;
        }
        function setProfile(value) {
            if (destroyed) return false;
            let next = null, error = '';
            try {next = normaliseProfile(value);} catch (invalid) {error = invalid.message;}
            const nextPacked = value !== null && value !== undefined;
            if (!error && !profileError && nextPacked === packedRequested && JSON.stringify(next) === JSON.stringify(profile))
                return true;
            cancelFrames(); cancelLoad?.(); cancelLoad = null;
            releaseMatte(); profile = next; profileError = error; packedRequested = nextPacked;
            if (error) return fallback(error);
            if (videoOnly) {clearCanvas(); mode = 'empty'; reason = ''; frames = 0; publish();}
            else if (ready) showPortrait();
            else {clearCanvas(); mode = 'empty'; reason = ''; publish();}
            return true;
        }
        function schedule(ticket) {
            if (!running || destroyed || ticket !== generation) return;
            if (typeof video.requestVideoFrameCallback === 'function') {
                frameCallback = video.requestVideoFrameCallback((_, metadata) => {
                    if (!running || destroyed || ticket !== generation) return;
                    frameCallback = null;
                    const mediaTime = metadata?.mediaTime;
                    if (!Number.isFinite(mediaTime) || mediaTime !== lastMediaTime) {
                        if (draw(video, true)) {
                            lastMediaTime = mediaTime;
                            frames++;
                            if (mode !== 'video') {mode = 'video'; reason = ''; publish();}
                        }
                    }
                    schedule(ticket);
                });
            } else if (typeof window.requestAnimationFrame === 'function') {
                // Compatibility browsers draw only when their media clock
                // changes. No fabricated idle motion or queued frame buffers.
                animationCallback = window.requestAnimationFrame(() => {
                    if (!running || destroyed || ticket !== generation) return;
                    animationCallback = null;
                    if (Number.isFinite(video.currentTime) && video.currentTime !== lastMediaTime && video.readyState >= 2) {
                        if (draw(video, true)) {
                            lastMediaTime = video.currentTime;
                            frames++;
                            if (mode !== 'video') {mode = 'video'; reason = ''; publish();}
                        }
                    }
                    schedule(ticket);
                });
            } else fallback('浏览器无法跟随真实人物视频帧，暂时显示原图灰底。');
        }
        function start() {
            if (destroyed) return false;
            cancelFrames();
            if (!ready) return fallback('本机透明人物尚未就绪，暂时显示原图灰底。');
            if (videoOnly) {
                if (profileError) return fallback(profileError);
                if (!profile) {clearCanvas(); mode = 'empty'; reason = ''; publish(); return false;}
                // Do not swap a valid decoded frame for the old photo or clear
                // it between short transport gaps in this same connection.
                if (mode !== 'video') mode = 'empty';
            } else {
                if (!draw(portrait)) return false;
                mode = 'portrait';
            }
            reason = ''; running = true;
            const ticket = generation;
            publish(); schedule(ticket);
            return running;
        }
        function stop({portrait: restorePortrait = true} = {}) {
            if (destroyed) return snapshot();
            cancelFrames();
            cancelLoad?.(); cancelLoad = null;
            if (videoOnly) {clearCanvas(); mode = 'empty'; reason = ''; frames = 0; publish();}
            else if (restorePortrait) {
                if (ready) showPortrait();
                else {
                    clearCanvas(); mode = 'fallback';
                    reason = reason || '本机透明人物尚未就绪，暂时显示原图灰底。';
                    publish();
                }
            } else {clearCanvas(); mode = 'empty'; reason = ''; publish();}
            return snapshot();
        }
        function contextLost(event) {
            event.preventDefault?.(); ready = false;
            fallback('浏览器人物画布已中断，暂时显示原图灰底。');
        }
        function destroy() {
            if (destroyed) return;
            cancelFrames(); cancelLoad?.(); cancelLoad = null;
            canvas?.removeEventListener?.('contextlost', contextLost);
            clearCanvas();
            releaseMatte(); profile = null; profileError = ''; packedRequested = false;
            mask = context = null; ready = false; destroyed = true;
            if (canvas) {canvas.width = 1; canvas.height = 1;}
            mode = 'destroyed'; reason = ''; publish();
        }
        canvas?.addEventListener?.('contextlost', contextLost);
        return {load, showPortrait, setProfile, start, stop, destroy, snapshot};
    }
    window.AvatarCompositor = {create};
})();
