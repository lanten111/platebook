/* PlateBook frontend behaviour: settings form, polygon editor, logs, Alpine store and helpers. */
        document.addEventListener('alpine:init', () => {
            window.configForm = function (data, vehicleObjects) {
                const cfg = JSON.parse(JSON.stringify(data));
                const VEHICLE_OBJECTS = vehicleObjects || ["car", "motorcycle", "bus", "truck", "van", "taxi", "bicycle", "license_plate"];
                if (!Array.isArray(cfg.objects)) cfg.objects = [];
                if (!Array.isArray(cfg.notification_zones)) cfg.notification_zones = [];
                cfg.notification_zones = cfg.notification_zones.join(', ');
                (cfg.cameras || []).forEach(cam => {
                    cam.zones = (cam.zones || []).join(', ');
                                        if (!Array.isArray(cam.polygons)) cam.polygons = [];
                });
                const savedCfg = JSON.parse(JSON.stringify(cfg));
                return {
                    cfg,
                    savedCfg,
                    changed(field) {
                        const a = this.cfg[field];
                        const b = this.savedCfg[field];
                        return Array.isArray(a) || Array.isArray(b)
                            ? JSON.stringify(a) !== JSON.stringify(b)
                            : a !== b;
                    },
                    saving: false,
                    polygonCameraIndex: null,
                    polygonField: null,
                    polygonMode: 'add',
                    openPolygonEditor(i, field, mode) {
                        this.polygonCameraIndex = i;
                        this.polygonField = field || null;
                        this.polygonMode = mode || 'add';
                    },
                    closePolygonEditor() {
                        this.polygonCameraIndex = null;
                        this.polygonField = null;
                        this.polygonMode = 'add';
                    },
                    customObject: '',
                    downloadingModels: false,
                    modelDownloadStatus: '',
                    allObjects: [...VEHICLE_OBJECTS, ...cfg.objects.filter(o => !VEHICLE_OBJECTS.includes(o))],
                    NUMERIC: ['mqtt_port', 'frigate_port', 'server_port', 'days_to_keep_media', 'binary_sensor_reset_in_sec',
                              'detection_timeout_in_sec', 'schedular_interval_in_minutes', 'frame_skip',
                              'continuous_motion_threshold',
                              'continuous_event_window_sec', 'continuous_retrigger_sec',
                              'mqtt_destination_port', 'guest_plate_expiry_hours',
                              'log_max_mb', 'log_backups'],
                    // settings that only take effect on an app restart — Save
                    // restarts automatically ONLY when one of these changed
                    RESTART_KEYS: ['detection_mode', 'detection_timeout_in_sec', 'frame_skip', 'detection_resize_factor',
                        'continuous_vehicle_model', 'continuous_vehicle_confidence', 'continuous_motion_threshold',
                        'continuous_event_window_sec', 'objects',
                        'mqtt_server', 'mqtt_port', 'mqtt_username', 'mqtt_password', 'frigate_url', 'frigate_host',
                        'frigate_port', 'frigate_mqtt_topic', 'discovery_topic', 'frigate_auth_enabled',
                        'mqtt_auth_enabled', 'frigate_username', 'frigate_password',
                        'destination_type', 'webhook_url', 'mqtt_use_frigate', 'mqtt_destination_server',
                        'mqtt_destination_port', 'mqtt_destination_username', 'mqtt_destination_password',
                        'mqtt_destination_auth_enabled', 'binary_sensor_reset_in_sec', 'schedular_interval_in_minutes',
                        'server_host', 'server_port', 'db_path', 'log_file_path', 'log_max_mb', 'log_backups',
                        'snapshots_path', 'clips_path', 'test_stream_dir'],
                    FLOAT: ['fuzzy_match', 'detection_resize_factor', 'continuous_vehicle_confidence'],
                    toggleObject(obj) {
                        const i = this.cfg.objects.indexOf(obj);
                        if (i >= 0) this.cfg.objects.splice(i, 1);
                        else this.cfg.objects.push(obj);
                    },
                    addCustomObject() {
                        const val = (this.customObject || '').trim();
                        if (val && !this.cfg.objects.includes(val)) {
                            this.cfg.objects.push(val);
                            if (!this.allObjects.includes(val)) this.allObjects.push(val);
                        }
                        this.customObject = '';
                    },
                    async preloadModels() {
                        this.downloadingModels = true;
                        this.modelDownloadStatus = 'Downloading configured models…';
                        try {
                            const resp = await fetch('/models/preload', { method: 'POST' });
                            const data = await resp.json().catch(() => ({}));
                            if (resp.ok && data.ok) {
                                const results = data.results || [];
                                const failed = results.filter(r => r.status !== 'ok').length;
                                this.modelDownloadStatus = failed
                                    ? `${results.length - failed} model(s) ready, ${failed} failed — see logs`
                                    : `${results.length} model(s) ready`;
                                Alpine.store('ui').notify(
                                    failed ? 'Some models failed to download — see logs' : 'Models downloaded',
                                    failed ? 'error' : 'success'
                                );
                            } else {
                                this.modelDownloadStatus = 'Download failed — see logs';
                                Alpine.store('ui').notify(data.error || 'Failed to download models', 'error');
                            }
                        } catch (e) {
                            this.modelDownloadStatus = 'Network error';
                            Alpine.store('ui').notify('Network error', 'error');
                        }
                        this.downloadingModels = false;
                    },
                    needsRestart(out) {
                        const saved = this.savedCfg || {};
                        for (const k of this.RESTART_KEYS) {
                            const a = out[k], b = saved[k];
                            const same = (Array.isArray(a) || Array.isArray(b))
                                ? JSON.stringify(a) === JSON.stringify(b)
                                : a === b;
                            if (!same) return true;
                        }
                        // detector/OCR model changes only take effect when the
                        // ALPR instance is rebuilt at startup
                        if (JSON.stringify(out.fast_alpr || {}) !== JSON.stringify(saved.fast_alpr || {})) return true;
                        // camera edits need a restart too — except the enabled
                        // toggle, which the watcher applies live
                        const cams = out.cameras || [], savedCams = saved.cameras || [];
                        if (cams.length !== savedCams.length) return true;
                        for (let i = 0; i < cams.length; i++) {
                            for (const k of Object.keys(cams[i])) {
                                if (k === 'enabled') continue;
                                if (JSON.stringify(cams[i][k]) !== JSON.stringify((savedCams[i] || {})[k])) return true;
                            }
                        }
                        return false;
                    },
                    async save(forceRestart) {
                        this.saving = true;
                        Alpine.store('ui').savingConfig = true;
                        const out = JSON.parse(JSON.stringify(this.cfg));
                        out.objects = (out.objects || []).filter(Boolean);
                        (out.cameras || []).forEach(cam => {
                            cam.zones = String(cam.zones || '').split(',').map(s => s.trim()).filter(Boolean);
                                                        cam.polygons = Array.isArray(cam.polygons) ? cam.polygons : [];
                        });
                        out.notification_zones = String(out.notification_zones || '').split(',')
                            .map(s => s.trim()).filter(Boolean);
                        this.NUMERIC.forEach(k => { out[k] = Number(out[k]) || 0; });
                        this.FLOAT.forEach(k => { const v = parseFloat(out[k]); out[k] = isNaN(v) ? 0 : v; });
                        try {
                            const resp = await fetch('/config', {
                                method: 'PUT',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ plate_recogniser: out }),
                            });
                            if (resp.ok) {
                                const restart = forceRestart === true || this.needsRestart(out);
                                this.savedCfg = JSON.parse(JSON.stringify(out));
                                this.saving = false;
                                Alpine.store('ui').savingConfig = false;
                                await Alpine.store('ui').syncSetup(true);
                                if (restart) {
                                    Alpine.store('ui').notify('Saved — restarting to apply');
                                    Alpine.store('ui').restartApp();
                                    return true;
                                }
                                Alpine.store('ui').notify('Setting updated');
                                htmx.ajax('GET', '/partials/config', { target: '#configPanel', swap: 'outerHTML' });
                                return true;
                            }
                            const err = await resp.json().catch(() => ({}));
                            Alpine.store('ui').notify(err.error || 'Failed to save configuration', 'error');
                        } catch (e) {
                            Alpine.store('ui').notify('Network error', 'error');
                        }
                        this.saving = false;
                        Alpine.store('ui').savingConfig = false;
                        return false;
                    },
                    removeCamera(i) {
                        if (!confirm('Remove camera ' + (this.cfg.cameras[i].name || i + 1) + '?')) return;
                        this.cfg.cameras.splice(i, 1);
                    },
                    async toggleCameraLive(i) {
                        // the enabled toggle applies instantly (no Save needed):
                        // the watcher picks up the change within a few seconds
                        const cam = this.cfg.cameras[i];
                        try {
                            if (await this.saveCamerasLive()) {
                                Alpine.store('ui').notify('Setting updated');
                                await Alpine.store('ui').syncSetup(false);
                            } else {
                                Alpine.store('ui').notify('Failed to update camera', 'error');
                                cam.enabled = !cam.enabled;  // revert on failure
                            }
                        } catch (e) {
                            Alpine.store('ui').notify('Network error', 'error');
                            cam.enabled = !cam.enabled;
                        }
                    },
                    async saveCamerasLive() {
                        const cameras = JSON.parse(JSON.stringify(this.cfg.cameras));
                        cameras.forEach(c => {
                            c.zones = String(c.zones || '').split(',').map(s => s.trim()).filter(Boolean);
                            c.polygons = Array.isArray(c.polygons) ? c.polygons : [];
                        });
                        const resp = await fetch('/config', {
                            method: 'PUT',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ plate_recogniser: { cameras } }),
                        });
                        if (resp.ok) {
                            this.savedCfg.cameras = JSON.parse(JSON.stringify(cameras));
                            return true;
                        }
                        return false;
                    },
                    async confirmAddCamera() {
                        const m = Alpine.store('ui').addCameraModal;
                        const name = (m.name || '').trim();
                        const url = (m.rtsp_url || '').trim();
                        if (!name || !url) {
                            Alpine.store('ui').notify('Name and RTSP URL are required', 'error');
                            return;
                        }
                        if (!Array.isArray(this.cfg.cameras)) this.cfg.cameras = [];
                        this.cfg.cameras.unshift({
                            name, rtsp_url: url, video_file_name: '', enabled: true,
                            zones: '', polygons: [],
                        });
                        const ok = await this.saveCamerasLive();
                        if (ok) {
                            Alpine.store('ui').closeAddCamera();
                            Alpine.store('ui').notify('Setting updated');
                            await Alpine.store('ui').syncSetup(true);
                        } else {
                            this.cfg.cameras.shift();  // revert on failure
                            Alpine.store('ui').notify('Failed to add camera', 'error');
                        }
                    },
                };
            };

            // turn hover-only setting descriptions into visible help text
            window.showSettingHelp = function () {
                const panel = document.getElementById('configPanel');
                if (!panel) return;
                const convert = () => {
                    panel.querySelectorAll('div[title], label[title]').forEach(el => {
                        if (el.closest('.polygon-modal')) return;  // keep editor hints as tooltips
                        const text = (el.getAttribute('title') || '').trim();
                        if (!text || el.querySelector(':scope > .help')) return;
                        el.removeAttribute('title');
                        const help = document.createElement('div');
                        help.className = 'help';
                        help.textContent = text;
                        el.appendChild(help);
                    });
                };
                convert();
                // freshly rendered conditionals (e.g. the Continuous Mode card
                // appearing when the Detection tab opens) carry unconverted
                // titles — watch for them instead of a one-shot pass
                if (!panel.__helpObserver) {
                    panel.__helpObserver = new MutationObserver(convert);
                    panel.__helpObserver.observe(panel, {childList: true, subtree: true});
                }
            };

            window.polygonEditor = function (camera, close, targetField, mode, saveOnFinish) {                // single-zone editor: one polygon per zone setting; what the
                // zone *does* comes from which camera field references its
                // name. Adding fixes the name; only editing may retype it.
                const DEFAULT_NAMES = {
                    zones: n => 'Zone ' + n,
                };
                const FIELD_LABELS = {
                    zones: 'Zones',
                };
                const lower = s => String(s || '').trim().toLowerCase();
                return {
                    camera,
                    field: targetField || 'zones',
                    isEdit: (mode || 'add') === 'edit',
                    zone: null,          // {name, points} — the edited polygon
                    existed: false,      // polygon already present in camera.polygons
                    existedName: '',     // name at open time, for rename sync
                    originalPolygons: JSON.parse(JSON.stringify(camera.polygons || [])),
                    originalFields: {
                        zones: camera.zones,
                    },
                    dragging: -1,
                    streamError: false,
                    frameWidth: 0,
                    frameHeight: 0,
                    img: null,
                    canvas: null,
                    ctx: null,
                    observer: null,
                    close,
                    saveOnFinish,
                    fieldLabel() { return FIELD_LABELS[this.field] || 'Zone'; },
                    fieldNames(field) {
                        return String(this.camera[field] || '')
                            .split(',').map(s => s.trim()).filter(Boolean);
                    },
                    fieldAdd(field, name) {
                        const names = this.fieldNames(field);
                        if (!names.some(n => lower(n) === lower(name))) names.push(name);
                        this.camera[field] = names.join(', ');
                    },
                    fieldReplace(oldName, newName) {
                        ['zones'].forEach(field => {
                            const names = this.fieldNames(field);
                            const i = names.findIndex(n => lower(n) === lower(oldName));
                            if (i >= 0) {
                                if (names.some(n => lower(n) === lower(newName))) names.splice(i, 1);
                                else names[i] = newName;
                                this.camera[field] = names.join(', ');
                            }
                        });
                    },
                    fieldRemove(name) {
                        ['zones'].forEach(field => {
                            const names = this.fieldNames(field);
                            const i = names.findIndex(n => lower(n) === lower(name));
                            if (i >= 0) {
                                names.splice(i, 1);
                                this.camera[field] = names.join(', ');
                            }
                        });
                    },
                    defaultName() {
                        const make = DEFAULT_NAMES[this.field] || DEFAULT_NAMES.zones;
                        const taken = (this.camera.polygons || []).map(z => lower(z.name));
                        let name, n = 1;
                        do { name = make(n); n++; } while (taken.includes(lower(name)));
                        return name;
                    },
                    init() {
                        if (this.isEdit) {
                            // Edit zone: the field references an existing name
                            const wanted = this.fieldNames(this.field)[0];
                            const found = (this.camera.polygons || []).find(z => lower(z.name) === lower(wanted));
                            if (found) {
                                this.zone = found;
                                this.existed = true;
                                this.existedName = wanted;
                            } else {
                                this.zone = { name: wanted, points: [] };
                                this.camera.polygons = [...(this.camera.polygons || []), this.zone];
                            }
                        } else {
                            // Add zone: fixed auto-generated name for this setting
                            const name = this.defaultName();
                            this.zone = { name, points: [] };
                            this.camera.polygons = [...(this.camera.polygons || []), this.zone];
                            this.fieldAdd(this.field, name);
                        }
                        this.$nextTick(() => {
                            this.img = this.$refs.stream;
                            this.canvas = this.$refs.canvas;
                            if (!this.img || !this.canvas) return;
                            this.ctx = this.canvas.getContext('2d');
                            this.img.addEventListener('load', () => this.redraw());
                            this.img.addEventListener('error', () => { this.streamError = true; });
                            if (window.ResizeObserver) {
                                this.observer = new ResizeObserver(() => this.redraw());
                                this.observer.observe(this.img);
                            }
                            fetch('/cameras/' + encodeURIComponent(this.camera.name || '') + '/frame-info')
                                .then(r => r.ok ? r.json() : {})
                                .then(data => {
                                    this.frameWidth = data.width || 0;
                                    this.frameHeight = data.height || 0;
                                })
                                .catch(() => {});
                            this.redraw();
                        });
                    },
                    destroy() {
                        if (this.observer) this.observer.disconnect();
                    },
                    pointFromEvent(evt) {
                        if (!this.img) return null;
                        const rect = this.img.getBoundingClientRect();
                        if (!rect.width || !rect.height) return null;
                        const x = (evt.clientX - rect.left) / rect.width;
                        const y = (evt.clientY - rect.top) / rect.height;
                        if (x < 0 || x > 1 || y < 0 || y > 1) return null;
                        return [Math.round(x * 10000) / 10000, Math.round(y * 10000) / 10000];
                    },
                    nearestVertex(evt) {
                        const p = this.pointFromEvent(evt);
                        if (!p || !this.zone) return -1;
                        let best = -1, bestDist = 0.02;
                        (this.zone.points || []).forEach((v, i) => {
                            const d = Math.hypot(v[0] - p[0], v[1] - p[1]);
                            if (d < bestDist) { bestDist = d; best = i; }
                        });
                        return best;
                    },
                    onPointerDown(evt) {
                        if (!this.zone) return;
                        this.canvas.setPointerCapture?.(evt.pointerId);
                        const near = this.nearestVertex(evt);
                        if (near >= 0) {
                            this.dragging = near;
                        } else {
                            const p = this.pointFromEvent(evt);
                            if (p) this.zone.points.push(p);
                        }
                        this.redraw();
                    },
                    onPointerMove(evt) {
                        if (this.dragging < 0 || !this.zone) return;
                        const p = this.pointFromEvent(evt);
                        if (p) this.zone.points[this.dragging] = p;
                        this.redraw();
                    },
                    onPointerUp(evt) {
                        this.canvas.releasePointerCapture?.(evt.pointerId);
                        this.dragging = -1;
                    },
                    onContextMenu(evt) {
                        evt.preventDefault();
                        if (!this.zone) return;
                        const near = this.nearestVertex(evt);
                        if (near >= 0) this.zone.points.splice(near, 1);
                        this.redraw();
                    },
                    remove() {
                        // Delete: drop the polygon and its field reference
                        this.camera.polygons = (this.camera.polygons || []).filter(z => z !== this.zone);
                        this.fieldRemove(this.existedName || (this.zone && this.zone.name) || '');
                        this.destroy();
                        this.close();
                    },
                    async finish() {
                        const valid = this.zone && (this.zone.points || []).length >= 3;
                        if (valid) {
                            // keep the polygon; sync the name into the fields
                            if (this.existedName && this.zone.name !== this.existedName) {
                                this.fieldReplace(this.existedName, this.zone.name);
                            }
                        } else {
                            // nothing drawn — drop the polygon and its reference
                            this.camera.polygons = (this.camera.polygons || []).filter(z => z !== this.zone);
                            if (this.existedName) this.fieldRemove(this.existedName);
                            else this.fieldRemove(this.zone?.name || '');
                        }
                        this.destroy();
                        this.close();
                        if (this.saveOnFinish) await this.saveOnFinish();
                    },
                    cancel() {
                        this.camera.polygons = this.originalPolygons;
                        Object.assign(this.camera, this.originalFields);
                        this.destroy();
                        this.close();
                    },
                    redraw() {
                        if (!this.canvas || !this.img) return;
                        const rect = this.img.getBoundingClientRect();
                        if (!rect.width || !rect.height) return;
                        const dpr = window.devicePixelRatio || 1;
                        this.canvas.width = Math.round(rect.width * dpr);
                        this.canvas.height = Math.round(rect.height * dpr);
                        this.canvas.style.width = rect.width + 'px';
                        this.canvas.style.height = rect.height + 'px';
                        this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
                        this.ctx.clearRect(0, 0, rect.width, rect.height);
                        const color = '#22c55e';
                        const pts = (this.zone && this.zone.points) || [];
                        if (pts.length >= 2) {
                            this.ctx.beginPath();
                            pts.forEach((p, j) => {
                                const x = p[0] * rect.width, y = p[1] * rect.height;
                                if (j === 0) this.ctx.moveTo(x, y); else this.ctx.lineTo(x, y);
                            });
                            if (pts.length >= 3) {
                                this.ctx.closePath();
                                this.ctx.fillStyle = color + '22';
                                this.ctx.fill();
                            }
                            this.ctx.strokeStyle = color;
                            this.ctx.lineWidth = 3;
                            this.ctx.stroke();
                        }
                        pts.forEach(p => {
                            this.ctx.beginPath();
                            this.ctx.arc(p[0] * rect.width, p[1] * rect.height, 6, 0, 2 * Math.PI);
                            this.ctx.fillStyle = color;
                            this.ctx.fill();
                            this.ctx.strokeStyle = '#fff';
                            this.ctx.lineWidth = 1;
                            this.ctx.stroke();
                        });
                    },
                };
            };

            Alpine.store('ui', {
                tab: window.PLATEBOOK?.tab || 'events',
                settingsTab: 'connections',
                savingConfig: false,
                addCameraModal: { open: false, name: '', rtsp_url: '' },
                openAddCamera() {
                    this.addCameraModal = { open: true, name: '', rtsp_url: '' };
                },
                closeAddCamera() {
                    this.addCameraModal.open = false;
                },
                selected: null,
                eventCount: window.PLATEBOOK?.eventCount ?? 0,
                eventsTotal: window.PLATEBOOK?.eventsTotal ?? 0,
                eventsPageSize: 10,
                eventsPage: window.PLATEBOOK?.eventsPage ?? 1,
                get hasNoEvents() { return this.eventCount === 0; },
                get pending() { return !this.selected || this.platesLoading === true || !this.evFinished(this.selected); },
                modalOpen: false,
                modalMode: 'add',
                modalData: { plate_id: '', number: '', vehicle_owner: '', vehicle_brand: '', vehicle_model: '', is_guest: false, expiry_hours: 24 },
                enableGuest: { open: false, plateId: '', number: '', hours: 24 },
                notif: { show: false, type: 'success', text: '' },
                loading: false,
                loadingText: '',
                detectionStatus: { mode: 'frigate', running: false, status: 'starting', since: null },
                refreshingEvents: false,
                _configDirty: false,
                _configPrefetching: false,
                _snapPlate: null,
                _pageSizeTimer: null,
                _eventsFitTimer: null,
                _debugFitTimer: null,
                eventPlates: [],
                platesLoading: false,
                mediaLoading: false,
                mediaError: false,
                snapLoading: false,
                snapError: false,
                selectedPlateId: null,
                sidebarCollapsed: localStorage.getItem('platebook.sidebarCollapsed') === '1',
                computeListPageSize(kind) {
                    const mobile = window.innerWidth <= 720;
                    const listSel = kind === 'debug' ? '#debugRunsCard .event-list' : '#eventsCard .event-list';
                    const rowSel = kind === 'debug' ? '#debugRunsCard .event-item' : '#eventsCard .event-item';
                    const listEl = document.querySelector(listSel);
                    const rowEl = document.querySelector(rowSel);
                    let rowH = 56;
                    if (rowEl) {
                        const h = rowEl.getBoundingClientRect().height;
                        if (h > 20) rowH = h;
                    }
                    rowH += 4; // gap between rows
                    let listH = listEl ? listEl.clientHeight : 0;
                    if (!listH || listH < 80) {
                        // estimate the card interior: column height - header - pager
                        listH = mobile
                            ? Math.max(180, window.innerHeight * 0.45)
                            : Math.max(180, window.innerHeight - 106 - 46 - 38);
                    }
                    return Math.max(3, Math.min(50, Math.floor(listH / rowH)));
                },
                applyPageSizes(reloadCurrent = true) {
                    const ev = this.computeListPageSize('events');
                    const dbg = this.computeListPageSize('debug');
                    const evChanged = ev !== this.eventsPageSize;
                    const dbgChanged = dbg !== this.debugPageSize;
                    this.eventsPageSize = ev;
                    this.debugPageSize = dbg;
                    if (!reloadCurrent) return;
                    if (evChanged && this.tab === 'events') {
                        this.eventsPage = 1;
                        this.refreshEvents();
                    }
                    if (dbgChanged && this.tab === 'test') this.loadDebugRuns(1);
                },
                tabPath(t) {
                    return { events: '/events', plates: '/plates', settings: '/settings', test: '/benchmark', logs: '/logs' }[t] || '/events';
                },
                tabFromPath(path) {
                    const p = String(path || '').replace(/\/+$/, '') || '/';
                    return { '/events': 'events', '/plates': 'plates', '/settings': 'settings', '/benchmark': 'test', '/logs': 'logs' }[p] || null;
                },
                init() {
                    const pathTab = this.tabFromPath(location.pathname);
                    if (pathTab) this.tab = pathTab;
                    window.addEventListener('popstate', () => {
                        const t = this.tabFromPath(location.pathname) || 'events';
                        this.tab = t;
                        this.activateTab(t);
                    });
                    this.startStatusPolling();
                    this.startStatsPolling();
                    this.refreshDebugRun();
                    this.applyPageSizes(false);
                    window.addEventListener('resize', () => {
                        clearTimeout(this._pageSizeTimer);
                        this._pageSizeTimer = setTimeout(() => this.applyPageSizes(true), 250);
                    });
                    if (this.tab === 'events') this.refreshEvents();
                    else this.activateTab(this.tab);
                    document.body.addEventListener('htmx:afterSettle', (e) => {
                        if (e.target.id === 'configPanel') this._configPrefetching = false;
                        if (e.target.id === 'configPanel' || (e.target.closest && e.target.closest('#configPanel'))) {
                            window.showSettingHelp && window.showSettingHelp();
                        }
                    });
                    setTimeout(() => this.prefetchConfig(), 700);
                },
                toggleSidebar() {
                    this.sidebarCollapsed = !this.sidebarCollapsed;
                    localStorage.setItem('platebook.sidebarCollapsed', this.sidebarCollapsed ? '1' : '0');
                },
                setup: window.PLATEBOOK?.setup || { mode: 'continuous', modes: { frigate: [], continuous: [] }, needsSetup: false },
                setupMode: window.PLATEBOOK?.setup?.mode || 'continuous',
                showSetup: localStorage.getItem('platebook.setupHidden') !== '1',
                get setupSteps() { return this.setup.modes?.[this.setupMode] || []; },
                get setupNeeded() {
                    return this.showSetup && (this.setup.needsSetup || this.setupSteps.some(s => !s.done));
                },
                async chooseSetupMode(mode) {
                    this.setupMode = mode;
                    this._configDirty = true;
                    try {
                        await fetch('/config', {
                            method: 'PUT',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ plate_recogniser: { detection_mode: mode } }),
                        });
                    } catch (e) { /* checklist still switches locally */ }
                    await Alpine.store('ui').syncSetup(false);
                },
                dismissSetup() {
                    this.showSetup = false;
                    localStorage.setItem('platebook.setupHidden', '1');
                },
                async syncSetup(redirectToSetup = false) {
                    try {
                        const resp = await fetch('/api/setup', { cache: 'no-store' });
                        if (!resp.ok) return false;
                        const data = await resp.json();
                        this.setup = data;
                        this.setupMode = data.mode;
                        if (data.needsSetup) {
                            if (redirectToSetup) {
                                this.showSetup = true;
                                localStorage.removeItem('platebook.setupHidden');
                                this.switchTab('events');
                            }
                            return true;
                        }
                        return false;
                    } catch (e) { return false; }
                },
                async openSetupStep(step) {
                    // persist the preselected mode before opening Settings so
                    // Frigate-specific sections don't appear in Continuous mode
                    await this.chooseSetupMode(this.setupMode);
                    if (step.settingsTab) this.settingsTab = step.settingsTab;
                    this.switchTab(step.tab || 'settings');
                },
                get detectionStatusLabel() {
                    const s = this.detectionStatus || {};
                    if (s.running) return s.mode === 'car' || s.mode === 'continuous' ? 'Detection running' : 'Frigate armed';
                    if (s.status && s.status.includes('reconnect')) return 'Detection reconnecting';
                    return 'Detection stopped';
                },
                async refreshDetectionStatus() {
                    try {
                        const resp = await fetch('/status', { cache: 'no-store' });
                        if (resp.ok) this.detectionStatus = await resp.json();
                    } catch (e) { /* keep last known state */ }
                },
                startStatusPolling() {
                    this.refreshDetectionStatus();
                    setInterval(() => this.refreshDetectionStatus(), 15000);
                    // live event statuses: poll only while something is unfinished
                    setInterval(() => {
                        if (this.tab === 'events' && this.hasProcessingEvents) this.refreshEvents();
                    }, 10000);
                    // live debug progress: poll only while a debug run is active
                    setInterval(() => {
                        if (this.tab !== 'test') return;
                        const active = this.processing || this.debugRuns.some(r => r.event_processing == 1 || r.status === 'running');
                        if (active) this.refreshDebugRun();
                    }, 2000);
                },
                hasProcessingEvents: false,
                sys: { cpu_pct: null, ram: null },
                startStatsPolling() {
                    const poll = async () => {
                        try {
                            const r = await fetch('/api/system/stats');
                            const j = await r.json();
                            this.sys = j;
                        } catch (e) { /* keep last values */ }
                    };
                    poll();
                    // second quick call so the CPU% delta is available right away
                    setTimeout(poll, 1200);
                    setInterval(poll, 5000);
                },
                pageWindow(current, total) {
                    const t = Math.max(1, total || 1);
                    const size = Math.min(5, t);
                    let start = Math.max(1, Math.min(current - 2, t - size + 1));
                    return Array.from({ length: size }, (_, i) => start + i);
                },
                async gotoEventsPage(page) {
                    const totalPages = Math.max(1, Math.ceil(this.eventsTotal / this.eventsPageSize));
                    const target = Math.min(Math.max(page, 1), totalPages);
                    if (target === this.eventsPage && this.eventCount) return;
                    this.eventsPage = target;
                    await this.refreshEvents();
                },
                async refreshEvents() {
                    if (this.refreshingEvents) return;
                    this.refreshingEvents = true;
                    try {
                        const prevFilter = document.getElementById('eventFilter')?.value;
                        const listEl = document.querySelector('#eventsCard .event-list');
                        const scrollTop = listEl ? listEl.scrollTop : 0;
                        // fetch only the current page (default 10), not all history
                        const offset = (this.eventsPage - 1) * this.eventsPageSize;
                        await htmx.ajax('GET', `/partials/events?limit=${this.eventsPageSize}&offset=${offset}`,
                                        { target: '#eventsCard', swap: 'innerHTML' });
                        await this.refreshDetectionStatus();
                        await populatePlateFilter();
                        const select = document.getElementById('eventFilter');
                        if (select) { select.value = prevFilter || 'all'; }
                        applyEventFilter();
                        applyEventVisibility();
                        const listElAfter = document.querySelector('#eventsCard .event-list');
                        if (listElAfter && scrollTop) listElAfter.scrollTop = scrollTop;
                        // keep the previously selected event selected if still present;
                        // otherwise land on the newest event in the list
                        const sel = this.selected;
                        const rows = Array.from(document.querySelectorAll('.event-item[data-row]'));
                        this.eventCount = rows.length;
                        this.eventRows = rows.length;
                        this.eventsTotal = parseInt(document.querySelector('#eventsCard .card[data-total]')?.dataset.total || '0') || this.eventsTotal;
                        // rows without finished_at are still being recorded —
                        // while any exists, the list polls itself so statuses
                        // (Processing → Done) change without a manual reload
                        this.hasProcessingEvents = rows.some(r => {
                            try { return !JSON.parse(r.dataset.row).finished_at; } catch (e) { return false; }
                        });
                        let chosen = null;
                        if (sel) {
                            const match = rows.find(r => {
                                try { return JSON.parse(r.dataset.row).event_id === sel.event_id; } catch (e) { return false; }
                            });
                            if (match) chosen = match;
                        }
                        if (!chosen) chosen = rows[0];
                        if (chosen) {
                            try { this.selectEvent(JSON.parse(chosen.dataset.row)); } catch (e) { /* ignore */ }
                        }
                    } catch (e) { /* keep the current view on transient errors */ }
                    finally {
                        this.refreshingEvents = false;
                        // Never let Events become scrollable: shrink the page
                        // size by one until every row fits the available height.
                        const list = document.querySelector('#eventsCard .event-list');
                        if (list && this.eventsPageSize > 1 && list.scrollHeight > list.clientHeight + 1) {
                            this.eventsPageSize -= 1;
                            this.eventsPage = 1;
                            clearTimeout(this._eventsFitTimer);
                            this._eventsFitTimer = setTimeout(() => this.refreshEvents(), 0);
                        }
                    }
                },
                evFinished(s) {
                    return !!(s && s.finished_at);
                },
                selectEvent(data) {
                    this.selected = data;
                    this.mediaLoading = true;
                    this.mediaError = false;
                    if (data && data.event_id) this.loadEventPlates(data.event_id);
                    else this.eventPlates = [];
                },
                async loadEventPlates(eventId) {
                    this.platesLoading = true;
                    this.eventPlates = [];
                    try {
                        const resp = await fetch('/plate-events/' + encodeURIComponent(eventId));
                        if (resp.ok) {
                            this.eventPlates = (await resp.json()) || [];
                            const best = this.eventPlates.reduce((a, b) => {
                                const n = p => parseFloat(String(p.confidence || '0').replace('%','')) || 0;
                                return !a || n(b) > n(a) ? b : a;
                            }, null);
                            this.selectedPlateId = best ? best.plate_event_id : null;
                        }
                    } catch (e) { this.eventPlates = []; this.selectedPlateId = null; }
                    finally { this.platesLoading = false; }
                },
                async resetRunSettings() {
                    // the Run Debug toolbar always reverts to the saved settings
                    // when the Debug screen is opened
                    try {
                        const resp = await fetch('/config');
                        if (!resp.ok) return;
                        const cfg = (await resp.json())['plate_recogniser'] || {};
                        const set = (id, v) => {
                            const el = document.getElementById(id);
                            if (el && v !== null && v !== undefined && v !== '') el.value = v;
                        };
                        set('runFrameSkip', cfg.frame_skip);
                        set('runResizeFactor', cfg.detection_resize_factor);
                        set('runTimeout', cfg.detection_timeout_in_sec);
                        set('runDetector', (cfg.fast_alpr || {}).plate_detector_model);
                        set('runOcr', (cfg.fast_alpr || {}).ocr_model);
                        set('runVehicle', cfg.continuous_vehicle_model);
                        set('runVehicleConfidence', cfg.continuous_vehicle_confidence);
                        set('runDirectionGrowth', cfg.continuous_direction_growth);
                        this.debugFrameSkipOverride = '';
                        this.debugResizeFactorOverride = '';
                        this.testUploadMode = cfg.detection_mode === 'frigate' ? 'frigate' : 'continuous';
                    } catch (e) { /* keep current values on transient errors */ }
                },
                prefetchConfig() {
                    // Warm the Settings form in the background so the first click
                    // is instant instead of waiting on a cold /partials/config fetch.
                    if (this._configPrefetching) return;
                    const panel = document.getElementById('configPanel');
                    if (panel && panel.children.length) return;
                    this._configPrefetching = true;
                    try {
                        htmx.ajax('GET', '/partials/config', { target: '#configPanel', swap: 'outerHTML' });
                    } catch (e) { this._configPrefetching = false; }
                },
                switchTab(t) {
                    this.tab = t;
                    const path = this.tabPath(t);
                    if (location.pathname !== path) history.pushState({ tab: t }, '', path);
                    this.activateTab(t);
                },
                activateTab(t) {
                    this.tab = t;
                    if (t === 'events') { this.refreshEvents(); this.refreshDetectionStatus(); }
                    if (t === 'logs') { window.dispatchEvent(new CustomEvent('logs-view-open')); }
                    if (t === 'plates') {
                        const grid = document.getElementById('platesGrid');
                        if (!grid || !grid.children.length) {
                            htmx.ajax('GET', '/partials/plates', { target: '#platesGrid', swap: 'innerHTML' });
                        }
                    }
                    if (t === 'settings') {
                        const panel = document.getElementById('configPanel');
                        if (this._configDirty || !panel || !panel.children.length) {
                            if (!this._configDirty && this._configPrefetching) return;
                            this._configDirty = false;
                            htmx.ajax('GET', '/partials/config', { target: '#configPanel', swap: 'outerHTML' });
                        }
                    }
                    if (t === 'test') { this.debugPageSize = this.computeListPageSize('debug'); this.loadDebugRuns(1); this.resetRunSettings(); }
                },
                openModal(mode, data = {}) {
                    this.modalMode = mode;
                    const defaultHours = window.PLATEBOOK?.guestExpiryHours || 24;
                    let expiryHours = defaultHours;
                    if (data.expires_at) {
                        const expiresMs = new Date(String(data.expires_at).slice(0, 19).replace(' ', 'T')).getTime();
                        const remaining = expiresMs - Date.now();
                        if (Number.isFinite(remaining) && remaining > 0) {
                            expiryHours = Math.max(1, Math.ceil(remaining / 3600000));
                        }
                    }
                    this.modalData = {
                        plate_id: data.plate_id || '',
                        number: data.number || data.detected_plate || '',
                        vehicle_owner: data.vehicle_owner || '',
                        vehicle_brand: data.vehicle_brand || '',
                        vehicle_model: data.vehicle_model || '',
                        is_guest: data.is_guest == 1 || data.is_guest === true,
                        expiry_hours: expiryHours,
                    };
                    this.modalOpen = true;
                    // focus the plate number field so typing starts immediately
                    setTimeout(() => {
                        const el = document.getElementById('plateNumberInput');
                        if (el) el.focus();
                    }, 60);
                    if (mode === 'add' && (data.detected_plate || data.number)) {
                        this.notify('Pre-filled with detected plate number. Add vehicle details below.');
                    }
                },
                closeModal() { this.modalOpen = false; },
                notify(text, type = 'success') {
                    this.notif = { show: true, type, text };
                    setTimeout(() => { this.notif.show = false; }, 3000);
                },
                showLoader(text = 'Processing...') { this.loading = true; this.loadingText = text; },
                hideLoader() { this.loading = false; },
                async restartApp() {
                    this.showLoader('Restarting app...');
                    try {
                        const resp = await fetch('/restart', { method: 'POST' });
                        if (!resp.ok) throw new Error();
                        this.notify('Restarting — please wait a moment');
                        for (let i = 0; i < 30; i++) {
                            await new Promise(r => setTimeout(r, 1000));
                            try {
                                const ping = await fetch('/', { cache: 'no-store' });
                                if (ping.ok) {
                                    this.hideLoader();
                                    this.notify('App is back online');
                                    return;
                                }
                            } catch (e) { /* still restarting */ }
                        }
                        this.hideLoader();
                        this.notify('Restart is taking longer than expected — refresh manually', 'error');
                    } catch (e) {
                        this.hideLoader();
                        this.notify('Failed to trigger restart', 'error');
                    }
                },
                get videoUrl() {
                    return this.selected ? '/events/clip/' + this.selected.event_id : '';
                },
                get replayVideoModalUrl() {
                    if (this.tab === 'test') {
                        return this.testResult ? '/events/clip/' + this.testResult.event_id : '';
                    }
                    if (this.tab === 'events') {
                        return (this.selected && this.evFinished(this.selected))
                            ? '/events/clip/' + this.selected.event_id : '';
                    }
                    return '';
                },
                async submitPlate() {
                    const d = this.modalData;
                    const isEdit = this.modalMode === 'edit' && d.plate_id;
                    this.showLoader(isEdit ? 'Updating plate...' : 'Registering plate...');
                    try {
                        const body = new URLSearchParams({
                            number: d.number, vehicle_owner: d.vehicle_owner, vehicle_brand: d.vehicle_brand,
                            vehicle_model: d.vehicle_model,
                            is_guest: d.is_guest ? '1' : '0',
                        });
                        if (d.is_guest) body.append('expiry_hours', String(d.expiry_hours || window.PLATEBOOK?.guestExpiryHours || 24));
                        const url = isEdit ? '/plates/' + d.plate_id : '/plates';
                        const resp = await fetch(url, { method: isEdit ? 'PUT' : 'POST', body });
                        this.hideLoader();
                        if (resp.ok) {
                            this.notify(isEdit ? 'Plate updated successfully!' : 'Plate registered successfully!');
                            this.closeModal();
                            htmx.ajax('GET', '/partials/plates', { target: '#platesGrid', swap: 'innerHTML' });
                            await Alpine.store('ui').syncSetup(true);
                        } else {
                            const err = await resp.json().catch(() => ({}));
                            this.notify(err.error || 'Failed to save plate', 'error');
                        }
                    } catch (e) {
                        this.hideLoader();
                        this.notify('Network error', 'error');
                    }
                },
                async deletePlate(plateId) {
                    if (!confirm('Are you sure you want to delete this plate?')) return;
                    this.showLoader('Deleting plate...');
                    try {
                        const resp = await fetch('/plates/' + plateId, { method: 'DELETE' });
                        this.hideLoader();
                        if (resp.ok) {
                            this.notify('Plate deleted successfully!');
                            htmx.ajax('GET', '/partials/plates', { target: '#platesGrid', swap: 'innerHTML' });
                        } else this.notify('Failed to delete plate', 'error');
                    } catch (e) { this.hideLoader(); this.notify('Network error', 'error'); }
                },
                async deleteEvent() {
                    const ev = this.selected;
                    if (!ev || !ev.event_id) return;
                    if (!confirm('Delete event ' + ev.event_id + '?\n\nThis removes the event, its detected plates, benchmark metrics and media files.')) return;
                    this.showLoader('Deleting event...');
                    try {
                        const resp = await fetch('/events/' + encodeURIComponent(ev.event_id), { method: 'DELETE' });
                        this.hideLoader();
                        if (resp.ok) {
                            this.notify('Event deleted successfully!');
                            this.selectEvent(null);
                            this.selectedPlateId = null;
                            this.eventPlates = [];
                            await this.refreshEvents();
                        } else this.notify('Failed to delete event', 'error');
                    } catch (e) { this.hideLoader(); this.notify('Network error', 'error'); }
                },
                testResult: null,
                debugModalOpen: false,
                debugLoading: false,
                debugRunsLoading: false,
                debugLoaded: false,
                debugActiveRunId: null,
                debugFile: null,
                debugFrameSkipOverride: '',
                debugResizeFactorOverride: '',
                get debugFrameSkip() { return this.debugFrameSkipOverride || (window.PLATEBOOK?.frameSkip ?? '—'); },
                get debugResizeFactor() { return this.debugResizeFactorOverride || (window.PLATEBOOK?.resizeFactor ?? '—'); },
                get debugTimeout() { return window.PLATEBOOK?.timeoutSec ?? '—'; },
                get debugVehicleConfidence() { return window.PLATEBOOK?.vehicleConfidence ?? '—'; },
                get debugDirectionGrowth() { return window.PLATEBOOK?.directionGrowth ?? '—'; },
                debugZoomSrc: null,
                videoModalSrc: null,
                debugRuns: [],
                debugRunsTotal: 0,
                debugPage: 1,
                debugPageSize: 10,
                debugSelectedId: null,
                debugSelectedPlateId: null,
                debugSnapError: false,
                testUploadMode: window.PLATEBOOK?.detectionMode === 'frigate' ? 'frigate' : 'continuous',
                processing: false,
                _uploadInFlight: false,
                _runningRowFetched: null,
                progressPct: null,
                progressText: null,
                testLogTimer: null,
                debugModeKind(mode) {
                    const m = String(mode || '').trim().toLowerCase();
                    if (m === 'continuous' || m === 'car') return 'continuous';
                    if (m === 'frigate' || m === 'alpr') return 'frigate';
                    return null;
                },
                debugModeLabel(mode) {
                    const k = this.debugModeKind(mode);
                    if (k === 'continuous') return 'Continuous mode';
                    if (k === 'frigate') return 'Frigate mode';
                    return mode || '—';
                },
                debugModeShortLabel(mode) {
                    const k = this.debugModeKind(mode);
                    if (k === 'continuous') return 'Continuous';
                    if (k === 'frigate') return 'Frigate';
                    return mode || 'Benchmark';
                },
                debugRunLabel(run) {
                    const raw = String((run && run.detected_at) || '');
                    const m = raw.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?/);
                    if (!m) return 'Run';
                    const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
                    const mon = months[parseInt(m[2], 10) - 1] || m[2];
                    return `Run · ${mon} ${parseInt(m[3], 10)}, ${m[4]}:${m[5]}:${m[6] || '00'}`;
                },
                get debugSelectedRow() {
                    return (this.debugRuns || []).find(r => r.event_id === this.debugSelectedId) || null;
                },
                get debugSelectedIsRunning() {
                    if (!this.debugSelectedId) return false;
                    if (this.processing && this.debugActiveRunId && this.debugSelectedId === this.debugActiveRunId) return true;
                    const row = this.debugSelectedRow;
                    return !!(row && (row.event_processing == 1 || row.status === 'running'));
                },
                get debugProgressText() {
                    if (this.processing && this.debugActiveRunId === this.debugSelectedId) {
                        return this.progressText || 'Running…';
                    }
                    return 'Running…';
                },
                makeDebugEventId() {
                    const d = new Date();
                    const p = n => String(n).padStart(2, '0');
                    return `test-upload-${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
                },
                syncDebugProgress(p) {
                    if (!p || !p.running) {
                        this._runningRowFetched = null;
                        if (this.processing && !this._uploadInFlight) {
                            this.processing = false;
                            this.stopTestLogs();
                            this.loadDebugRuns(1);
                        }
                        return;
                    }
                    this.processing = true;
                    this.debugActiveRunId = p.event_id || null;
                    if (p.event_id && !this.debugRuns.some(r => r.event_id === p.event_id)) {
                        this.debugRuns.unshift({
                            event_id: p.event_id, status: 'running',
                            settings: { debug_mode: this.testUploadMode },
                            detected_at: new Date().toISOString().replace('T', ' ').slice(0, 23),
                        });
                        this.debugRunsTotal += 1;
                    }
                    if (p.event_id && !this._uploadInFlight && this._runningRowFetched !== p.event_id) {
                        this._runningRowFetched = p.event_id;
                        this.loadDebugRuns(1);
                    }
                    if (p.total > 0) {
                        this.progressPct = Math.min(100, Math.round((p.frames || 0) / p.total * 100));
                        this.progressText = `Running — ${this.progressPct}% (${p.frames || 0}/${p.total} frames)`;
                    } else if ((p.frames || 0) > 0) {
                        this.progressPct = null;
                        this.progressText = `Running — ${p.frames} frames`;
                    } else {
                        this.progressPct = null;
                        this.progressText = 'Starting…';
                    }
                },
                async refreshDebugRun() {
                    try {
                        const resp = await fetch('/test-video/progress', { cache: 'no-store' });
                        if (resp.ok) this.syncDebugProgress(await resp.json());
                    } catch (e) { /* ignore transient errors */ }
                },
                startTestLogs() {
                    this.stopTestLogs();
                    this.testLogTimer = setInterval(async () => {
                        try {
                            const progressResp = await fetch('/test-video/progress', { cache: 'no-store' });
                            if (progressResp.ok) this.syncDebugProgress(await progressResp.json());
                        } catch (e) { /* keep polling on transient errors */ }
                    }, 1500);
                },
                stopTestLogs() {
                    if (this.testLogTimer) { clearInterval(this.testLogTimer); this.testLogTimer = null; }
                    this.progressPct = null;
                    this.progressText = null;
                    this.debugActiveRunId = null;
                },
                async loadDebugRuns(page) {
                    const target = page || this.debugPage || 1;
                    const offset = (target - 1) * this.debugPageSize;
                    this.debugRunsLoading = true;
                    try {
                        const resp = await fetch(`/api/metrics?event_type=debug&limit=${this.debugPageSize}&offset=${offset}`);
                        if (!resp.ok) return;
                        const data = await resp.json();
                        this.debugRuns = data.rows || [];
                        this.debugRunsTotal = data.total || 0;
                        this.debugPage = target;
                        // Landing on the tab should show results immediately.
                        // Skip still-running rows (they have no metrics yet).
                        const firstReady = this.debugRuns.find(r => !(r.event_processing == 1 || r.status === 'running'));
                        const selectedRow = this.debugSelectedId
                            ? this.debugRuns.find(r => r.event_id === this.debugSelectedId) : null;
                        const selectedReady = selectedRow && !(selectedRow.event_processing == 1 || selectedRow.status === 'running');
                        if (!this.testResult && !this.debugLoading && selectedReady) {
                            // a selected running run just finished — load its results
                            await this.selectDebugRun(selectedRow);
                        } else if (!this.testResult && !this.debugSelectedId && firstReady) {
                            await this.selectDebugRun(firstReady);
                        }
                    } catch (e) { /* keep the current list on transient errors */ }
                    finally {
                        this.debugRunsLoading = false;
                        this.debugLoaded = true;
                        clearTimeout(this._debugFitTimer);
                        this._debugFitTimer = setTimeout(() => {
                            const list = document.querySelector('#debugRunsCard .event-list');
                            if (list && this.debugPageSize > 1 && list.scrollHeight > list.clientHeight + 1) {
                                this.debugPageSize -= 1;
                                this.debugPage = 1;
                                this.loadDebugRuns(1);
                            }
                        }, 0);
                    }
                },
                confidenceBelowFuzzy(confidence) {
                    const raw = String(confidence ?? '').trim();
                    let score = parseFloat(raw.replace('%', ''));
                    if (!Number.isFinite(score)) return false;
                    if (!raw.includes('%') && score <= 1) score *= 100;
                    const settings = (this.selected && this.selected.metrics && this.selected.metrics.settings) || {};
                    let fuzzy = parseFloat(settings.fuzzy_match ?? 0.9);
                    if (!Number.isFinite(fuzzy)) fuzzy = 0.9;
                    if (fuzzy <= 1) fuzzy *= 100;
                    return score < fuzzy;
                },
                async selectDebugRun(row) {
                    const id = row && row.event_id;
                    if (!id) return;
                    const seq = (this._debugSelectSeq || 0) + 1;
                    this._debugSelectSeq = seq;
                    this.debugSelectedId = id;
                    this.debugSnapError = false;
                    if (row.event_processing == 1 || row.status === 'running') {
                        // still processing — no metrics to load yet, polling will refresh
                        this.debugLoading = false;
                        this.testResult = null;
                        this.debugSelectedPlateId = null;
                        this.debugZoomSrc = null;
                        return;
                    }
                    this.debugLoading = true;
                    this.testResult = null;
                    this.debugSelectedPlateId = null;
                    this.debugZoomSrc = null;
                    try {
                        const [metricsResp, platesResp] = await Promise.all([
                            fetch('/api/metrics/' + encodeURIComponent(id)),
                            fetch('/plate-events/' + encodeURIComponent(id)),
                        ]);
                        if (seq !== this._debugSelectSeq) return;
                        if (!metricsResp.ok) { this.notify('Metrics not found for this run', 'error'); return; }
                        const metrics = await metricsResp.json();
                        const plates = platesResp.ok ? await platesResp.json() : [];
                        if (seq !== this._debugSelectSeq) return;
                        const matched = (plates || []).filter(p => p.identified == 1).length;
                        const bestPlate = (plates || []).reduce((a, b) => {
                            const n = p => parseFloat(String(p.confidence || '0').replace('%', '')) || 0;
                            return !a || n(b) > n(a) ? b : a;
                        }, null);
                        this.debugSelectedPlateId = bestPlate ? bestPlate.plate_event_id : null;
                        const extra = metrics.extra || {};
                        this.debugSelectedId = id;
                        // the Run Debug toolbar now reflects the SELECTED run's
                        // settings and models (falls back to current values it
                        // doesn't record)
                        {
                            const st = metrics.settings || {};
                            const md = metrics.models || {};
                            const set = (elId, v) => {
                                const el = document.getElementById(elId);
                                if (el && v !== null && v !== undefined && v !== '') el.value = v;
                            };
                            set('runFrameSkip', st.frame_skip);
                            set('runResizeFactor', st.resize_factor);
                            set('runTimeout', st.detection_timeout_in_sec);
                            set('runDetector', md.plate_detector_model);
                            set('runOcr', md.ocr_model);
                            set('runVehicle', md.vehicle_model);
                            set('runVehicleConfidence', st.continuous_vehicle_confidence);
                            set('runDirectionGrowth', st.continuous_direction_growth);
                            this.testUploadMode = this.debugModeKind(st.debug_mode) || this.testUploadMode;
                        }
                        this.testResult = {
                            event_id: id,
                            detected_at: metrics.detected_at || row.detected_at || null,
                            timings: metrics.timings || {},
                            models: metrics.models || {},
                            settings: metrics.settings || {},
                            assessment: metrics.assessment || {},
                            plates: plates || [],
                            direction: extra.direction || null,
                            debug_mode: (metrics.settings && metrics.settings.debug_mode) || 'continuous',
                            reads: {
                                prediction_frames: (metrics.timings || {}).frames_processed || 0,
                                frames_with_read: (plates || []).length,
                                frames_matched_registered: matched,
                                accuracy_pct: (plates || []).length ? Math.round(matched / plates.length * 100) : null,
                                distinct_texts: new Set((plates || []).map(p => p.detected_plate)).size,
                                per_plate: Object.entries((extra.raw_reads || []).reduce((acc, r) => {
                                    if (r.text) acc[r.text] = (acc[r.text] || 0) + 1;
                                    return acc;
                                }, {})).map(([text, count]) => ({ text, count })),
                            },
                            car_detections: (extra.car_detections || []).map(d => ({
                                frame: d.frame, label: d.label, confidence: d.confidence,
                                bounding_box: { x1: (d.box || [])[0], y1: (d.box || [])[1],
                                                x2: (d.box || [])[2], y2: (d.box || [])[3] },
                            })),
                            vehicle_stats: (metrics.timings || {}).car_reads ? {
                                detections: (extra.car_detections || []).length,
                                frames_with_vehicle: new Set((extra.car_detections || []).map(d => d.frame)).size,
                                distinct_labels: [...new Set((extra.car_detections || []).map(d => d.label))],
                                avg_confidence: 0,
                            } : { detections: 0, frames_with_vehicle: 0, distinct_labels: [], avg_confidence: 0 },
                            warmup_ms: null,
                        };
                    } catch (e) {
                        if (seq === this._debugSelectSeq) this.notify('Network error', 'error');
                    } finally {
                        if (seq === this._debugSelectSeq) this.debugLoading = false;
                    }
                },
                async uploadTestVideo() {
                    const input = document.getElementById('testVideoFile');
                    const file = (input && input.files && input.files[0]) || this.debugFile;
                    if (!file) { this.notify('Select a video file first', 'error'); return; }
                    const readVal = id => (document.getElementById(id)?.value || '').trim();
                    const isContinuous = this.testUploadMode === 'continuous';
                    const overrides = {
                        frameSkip: readVal('runFrameSkip'),
                        resizeFactor: readVal('runResizeFactor'),
                        timeout: readVal('runTimeout'),
                        detector: readVal('runDetector'),
                        ocr: readVal('runOcr'),
                        vehicle: isContinuous ? readVal('runVehicle') : '',
                        vehicleConfidence: isContinuous ? readVal('runVehicleConfidence') : '',
                        directionGrowth: isContinuous ? readVal('runDirectionGrowth') : '',
                    };
                    // keep the File in the store too — x-if tears down the
                    // modal's input as soon as it closes
                    this.debugModalOpen = false;
                    const eventId = this.makeDebugEventId();
                    const modeKind = this.debugModeKind(this.testUploadMode) || 'continuous';
                    this.testResult = null;
                    this.processing = true;
                    this._uploadInFlight = true;
                    this.debugSelectedId = eventId;
                    this.debugSelectedPlateId = null;
                    this.debugSnapError = false;
                    // Show the run immediately in Benchmark Runs while the upload
                    // request runs; the server creates the matching DB row.
                    this.debugRuns = [{
                        event_id: eventId, status: 'running',
                        settings: { debug_mode: modeKind },
                        detected_at: new Date().toISOString().replace('T', ' ').slice(0, 23),
                    }, ...this.debugRuns.filter(r => r.event_id !== eventId)];
                    this.debugRunsTotal += 1;
                    this.startTestLogs();
                    this.debugActiveRunId = eventId;
                    this.progressPct = null;
                    this.progressText = 'Starting…';
                    try {
                        const fd = new FormData();
                        fd.append('video', file);
                        fd.append('event_id', eventId);
                        fd.append('debug_mode', modeKind);
                        if (overrides.frameSkip) fd.append('frame_skip', overrides.frameSkip);
                        if (overrides.resizeFactor) fd.append('resize_factor', overrides.resizeFactor);
                        if (overrides.timeout) fd.append('timeout_sec', overrides.timeout);
                        if (overrides.detector) fd.append('detector_model', overrides.detector);
                        if (overrides.ocr) fd.append('ocr_model', overrides.ocr);
                        if (overrides.vehicle) fd.append('vehicle_model', overrides.vehicle);
                        if (overrides.vehicleConfidence) fd.append('vehicle_confidence', overrides.vehicleConfidence);
                        if (overrides.directionGrowth) fd.append('direction_growth', overrides.directionGrowth);
                        const resp = await fetch('/test-video', { method: 'POST', body: fd });
                        const data = await resp.json().catch(() => ({}));
                        if (resp.ok) {
                            try {
                                const metricsResp = await fetch('/api/metrics/' + encodeURIComponent(data.event_id));
                                if (metricsResp.ok) {
                                    const metrics = await metricsResp.json();
                                    data.models = metrics.models || {};
                                    data.settings = metrics.settings || {};
                                    data.timings = { ...(data.timings || {}), ...(metrics.timings || {}) };
                                    if (data.direction == null && metrics.extra) data.direction = metrics.extra.direction ?? null;
                                    data.reads = { ...(data.reads || {}), ...{
                                        prediction_frames: (metrics.timings || {}).frames_processed || 0,
                                        frames_with_read: (data.plates || []).length,
                                        distinct_texts: new Set((data.plates || []).map(p => p.detected_plate)).size,
                                    } };
                                }
                            } catch (e) { /* keep the upload response as-is */ }
                            // Keep whatever the user has selected: only switch the
                            // middle/right panels to the new run if it is still the
                            // selected row (the user may have clicked an older run).
                            const wasSelected = !this.debugSelectedId || this.debugSelectedId === eventId;
                            if (wasSelected) {
                                this.testResult = data;
                                this.debugSelectedId = data.event_id;
                                this.debugSnapError = false;
                                const best = (data.plates || []).reduce((a, b) => {
                                    const n = p => parseFloat(String(p.confidence || '0').replace('%', '')) || 0;
                                    return !a || n(b) > n(a) ? b : a;
                                }, null);
                                this.debugSelectedPlateId = best ? best.plate_event_id : null;
                            }
                            const nPlates = (data.plates || []).length;
                            const nVeh = (data.car_detections || []).length;
                            if (this.debugModeKind(data.debug_mode) === 'continuous') {
                                this.notify(`Benchmark finished — ${nPlates} plate(s), ${nVeh} vehicle detection(s)`);
                            } else {
                                this.notify(nPlates ? `Benchmark finished — ${nPlates} plate(s)` : 'Benchmark finished — no plates detected');
                            }
                        } else {
                            this.notify(data.error || 'Failed to process video', 'error');
                        }
                    } catch (e) {
                        this.notify('Network error', 'error');
                    } finally {
                        this.processing = false;
                        this._uploadInFlight = false;
                        this.debugFile = null;
                        this.stopTestLogs();
                        this.loadDebugRuns(1);
                    }
                },
                async cancelTestVideo() {
                    try {
                        const resp = await fetch('/test-video/cancel', { method: 'POST' });
                        if (resp.ok) {
                            const data = await resp.json();
                            this.notify(data.cancelled?.length
                                ? 'Stopping — partial results are kept'
                                : (data.message || 'Nothing to stop'));
                        }
                    } catch (e) { this.notify('Network error', 'error'); }
                },
                async togglePlate(plateId, enabled, plate = {}) {
                    if (enabled && plate.isGuest) {
                        // a guest plate needs a window when (re)enabled — ask
                        // for the duration instead of silently re-using a
                        // stale (likely expired) one
                        this.enableGuest = {
                            open: true, plateId,
                            number: plate.number || '',
                            hours: window.PLATEBOOK?.guestExpiryHours || 24,
                        };
                        return;
                    }
                    this.showLoader(enabled ? 'Enabling plate...' : 'Disabling plate...');
                    try {
                        const body = new URLSearchParams({ enabled: enabled ? '1' : '0' });
                        const resp = await fetch('/plates/' + plateId, { method: 'PUT', body });
                        this.hideLoader();
                        if (resp.ok) this.notify('Plate ' + (enabled ? 'enabled' : 'disabled') + ' successfully!');
                        else this.notify('Failed to update plate status', 'error');
                        htmx.ajax('GET', '/partials/plates', { target: '#platesGrid', swap: 'innerHTML' });
                    } catch (e) { this.hideLoader(); this.notify('Network error', 'error'); }
                },
                async confirmEnableGuest() {
                    const g = this.enableGuest;
                    this.enableGuest.open = false;
                    this.showLoader('Enabling guest plate...');
                    try {
                        const hours = g.hours || window.PLATEBOOK?.guestExpiryHours || 24;
                        const body = new URLSearchParams({ enabled: '1', expiry_hours: String(hours) });
                        const resp = await fetch('/plates/' + g.plateId, { method: 'PUT', body });
                        this.hideLoader();
                        if (resp.ok) this.notify('Guest plate enabled — valid for ' + hours + 'h');
                        else this.notify('Failed to update plate status', 'error');
                        htmx.ajax('GET', '/partials/plates', { target: '#platesGrid', swap: 'innerHTML' });
                    } catch (e) { this.hideLoader(); this.notify('Network error', 'error'); }
                },
                cancelEnableGuest() {
                    this.enableGuest.open = false;
                    // the toggle already flipped visually — reload the grid to
                    // show the plate's real state
                    htmx.ajax('GET', '/partials/plates', { target: '#platesGrid', swap: 'innerHTML' });
                },
            });
        });

        window.logViewer = function () {
            return {
                lines: [],
                paused: false,
                level: '',
                lineCount: 300,
                hideAccess: true,
                timer: null,
                async fetchLogs() {
                    if (this.paused) return;
                    // decide whether to stick to the bottom BEFORE the content
                    // is replaced: once new lines append, "near bottom" drifts
                    const el = this.$refs.logbox;
                    const stick = !el || (el.scrollHeight - el.scrollTop - el.clientHeight < 80);
                    try {
                        const params = new URLSearchParams({ lines: String(this.lineCount) });
                        if (this.level) params.append('level', this.level);
                        if (this.hideAccess) params.append('hide_access', 'true');
                        const resp = await fetch('/logs?' + params.toString());
                        if (resp.ok) {
                            const data = await resp.json();
                            this.lines = data.lines || [];
                            this.$nextTick(() => {
                                const box = this.$refs.logbox;
                                if (box && stick) box.scrollTop = box.scrollHeight;
                            });
                        }
                    } catch (e) { /* keep last logs on transient errors */ }
                },
                togglePause() {
                    this.paused = !this.paused;
                    if (!this.paused) this.fetchLogs();
                },
                start() {
                    if (this.timer) return;  // never run two pollers
                    this.fetchLogs();
                    this.timer = setInterval(() => this.fetchLogs(), 2000);
                },
                stop() {
                    if (this.timer) { clearInterval(this.timer); this.timer = null; }
                },
            };
        };


        window.parseTrigger = function (s) {
            const out = { by: '—', hits: null, vehicle: null, confidence: null, crop: null, after: null };
            if (!s) return out;
            if (/(\d+) consecutive/.test(s)) { out.by = 'Vehicle detector'; out.hits = +RegExp.$1; }
            else if (/saw nothing/i.test(s)) out.by = 'Motion only';
            else if (/plate/i.test(s)) out.by = 'Plate read';
            const lm = s.match(/(?:^|, )([a-z]+) ([0-9.]+)(?:,|$)/i);
            if (lm && lm[1].length <= 12) {
                out.vehicle = lm[1];
                out.confidence = Math.round(parseFloat(lm[2]) * 100) + '%';
            }
            const cm = s.match(/crop ([0-9]+x[0-9]+)/i);
            if (cm) out.crop = cm[1];
            const am = s.match(/([0-9.]+)s after/i);
            if (am) out.after = am[1] + 's';
            return out;
        };
        window.edShortTime = function (v) { return (v || '—').slice(0, 19); };

        let eventFilter = { mode: 'all', plate: '' };

        function eventMatches(rowData) {
            if (eventFilter.mode === 'with-plates') return rowData.plate_found == 1;
            if (eventFilter.mode === 'registered') return (rowData.matched_plates || []).length > 0;
            if (eventFilter.mode === 'plate') {
                const plate = (eventFilter.plate || '').toUpperCase();
                return (rowData.matched_plates || []).some(p => p.toUpperCase() === plate);
            }
            return true;
        }

        function applyEventFilter() {
            const select = document.getElementById('eventFilter');
            const value = select.value || 'all';
            if (value.startsWith('plate:')) {
                eventFilter = { mode: 'plate', plate: value.slice(6) };
            } else {
                eventFilter = { mode: value, plate: '' };
            }
            applyEventVisibility();
        }

        async function populatePlateFilter() {
            try {
                const resp = await fetch('/plates');
                if (!resp.ok) return;
                const plates = await resp.json();
                const group = document.getElementById('eventFilterPlates');
                if (!group) return;
                group.innerHTML = plates
                    .filter(p => p.number)
                    .map(p => `<option value="plate:${p.number}">Plate ${p.number}</option>`)
                    .join('');
            } catch (e) { /* filter stays without plate options */ }
        }

        function applyEventVisibility() {
            const all = Array.from(document.querySelectorAll('.event-item[data-row]'));
            all.forEach(g => {
                let ok = true;
                try { ok = eventMatches(JSON.parse(g.dataset.row)); } catch (e) { ok = true; }
                g.style.display = ok ? '' : 'none';
            });
        }

        window.addEventListener('DOMContentLoaded', () => {
            populatePlateFilter();
            const groups = Array.from(document.querySelectorAll('.event-item[data-row]'));
            if (groups.length > 0) {
                applyEventVisibility();
                const first = groups[0];
                if (first && window.Alpine) {
                    Alpine.store('ui').selectEvent(JSON.parse(first.dataset.row));
                }
            }
        });
    
