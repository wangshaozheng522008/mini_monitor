
const EMPTY_SAMPLE = {cpu: {}, memory: {}, gpus: []};
const DASH = '—';

function formatReading(value, unit) {
    return Number.isFinite(value) ? `${Math.round(value)}${unit}` : DASH;
}

function formatSharedMemory(kib) {
    if (!Number.isFinite(kib))
        return DASH;
    if (kib >= 1048576)
        return `${(kib / 1048576).toFixed(1)} GiB`;
    if (kib > 0 && kib < 1024)
        return `${Math.round(kib)} KiB`;
    return `${Math.round(kib / 1024)} MiB`;
}

var PerformanceMonitor = class PerformanceMonitor {
    constructor(uuid, directory) {
        this._uuid = uuid;
        this._directory = directory;
        this._chinese = GLib.get_language_names()[0].startsWith('zh');
        this._retryId = 0;
    }

    enable() {
        this._button = new PanelMenu.Button(0, this._chinese ? '性能监控' : 'Performance Monitor');
        this._bar = new St.BoxLayout({style_class: 'mini-monitor-bar'});
        this._button.add_child(this._bar);
        this._cpu = this._addMetric('cpu');
        this._ram = this._addMetric('memory', 'memory');
        this._cpuTemp = this._addMetric('temperature', 'temperature');
        this._gpu = this._addMetric('gpu');
        this._gpuTemp = this._addMetric('temperature', 'temperature');

        this._cpuRow = this._addMenuRow(this._button.menu, 'CPU');
        this._ramRow = this._addMenuRow(this._button.menu, this._chinese ? '物理内存' : 'Physical memory');
        this._sharedRow = this._addMenuRow(this._button.menu, this._chinese ? '共享内存' : 'Shared memory');
        this._gpuRows = new PopupMenu.PopupMenuSection();
        this._button.menu.addMenuItem(new PopupMenu.PopupSeparatorMenuItem());
        this._button.menu.addMenuItem(this._gpuRows);
        this._gpuItems = new Map();
        this._gpuList = null;

        this._show(EMPTY_SAMPLE);
        Main.panel.addToStatusArea(this._uuid, this._button, 0, 'right');
        this._startSampler();
    }

    disable() {
        if (this._retryId) {
            GLib.source_remove(this._retryId);
            this._retryId = 0;
        }
        this._stopSampler();
        this._button?.destroy();
        this._button = null;
    }

    _addMetric(icon, kind = 'percent') {
        const group = new St.BoxLayout({style_class: 'mini-monitor-metric'});
        const file = this._directory.resolve_relative_path(`icons/${icon}-symbolic.svg`);
        group.add_child(new St.Icon({
            gicon: new Gio.FileIcon({file}),
            style_class: 'mini-monitor-icon',
        }));
        const label = new St.Label({
            y_align: Clutter.ActorAlign.CENTER,
            style_class: `mini-monitor-${kind}`,
        });
        group.add_child(label);
        this._bar.add_child(group);
        return label;
    }

    _addMenuRow(menu, name) {
        const row = new PopupMenu.PopupBaseMenuItem({reactive: false, can_focus: false});
        row.add_child(new St.Label({text: name, x_expand: true}));
        const value = new St.Label({x_align: Clutter.ActorAlign.END});
        row.add_child(value);
        menu.addMenuItem(row);
        return value;
    }

    _show({cpu, memory, gpus}) {
        const primary = gpus.find(gpu => Number.isFinite(gpu.usage) || Number.isFinite(gpu.temperature))
            ?? gpus[0] ?? {};
        const cpuUsage = formatReading(cpu.usage, '%');
        const cpuTemp = formatReading(cpu.temperature, '°C');
        const memoryUsage = formatReading(memory.usage, '%');
        const sharedMemory = formatSharedMemory(memory.shared_kib);
        const gpuUsage = formatReading(primary.usage, '%');
        const gpuTemp = formatReading(primary.temperature, '°C');
        this._cpu.text = cpuUsage;
        this._ram.text = `${memoryUsage} · ${sharedMemory}`;
        this._cpuTemp.text = cpuTemp;
        this._gpu.text = gpuUsage;
        this._gpuTemp.text = gpuTemp;
        this._button.set_accessible_name(this._chinese
            ? `CPU ${cpuUsage}，物理内存 ${memoryUsage}，共享内存 ${sharedMemory}，CPU 温度 ${cpuTemp}，GPU ${gpuUsage}，GPU 温度 ${gpuTemp}`
            : `CPU ${cpuUsage}, physical memory ${memoryUsage}, shared memory ${sharedMemory}, CPU temperature ${cpuTemp}, GPU ${gpuUsage}, GPU temperature ${gpuTemp}`);
        this._cpuRow.text = `${cpuUsage}   ${cpuTemp}`;
        this._ramRow.text = Number.isFinite(memory.used_kib)
            ? `${(memory.used_kib / 1048576).toFixed(1)} / ${(memory.total_kib / 1048576).toFixed(1)} GiB   ${memoryUsage}`
            : DASH;
        this._sharedRow.text = sharedMemory;
        this._showGpus(gpus);
    }

    _showGpus(gpus) {
        const list = JSON.stringify(gpus.map(({id, name}) => [id, name]));
        if (this._gpuList !== list) {
            this._gpuList = list;
            this._gpuRows.removeAll();
            this._gpuItems.clear();
            if (!gpus.length)
                this._addMenuRow(this._gpuRows, 'GPU').text = DASH;
            for (const gpu of gpus)
                this._gpuItems.set(gpu.id, this._addMenuRow(this._gpuRows, gpu.name));
        }
        for (const {id, usage, temperature} of gpus)
            this._gpuItems.get(id).text = `${formatReading(usage, '%')}   ${formatReading(temperature, '°C')}`;
    }

    _startSampler() {
        try {
            const script = this._directory.get_child('sample.py').get_path();
            this._process = Gio.Subprocess.new(['/usr/bin/python3', script], Gio.SubprocessFlags.STDOUT_PIPE);
            const stream = new Gio.DataInputStream({base_stream: this._process.get_stdout_pipe()});
            this._cancellable = new Gio.Cancellable();
            this._readSample(stream, this._cancellable);
        } catch (error) {
            this._samplerFailed(error);
        }
    }

    _readSample(stream, cancellable) {
        stream.read_line_async(GLib.PRIORITY_DEFAULT, cancellable, (source, result) => {
            if (cancellable.is_cancelled())
                return;
            try {
                const [line] = source.read_line_finish_utf8(result);
                if (line === null) {
                    this._samplerFailed();
                    return;
                }
                this._show(JSON.parse(line));
                this._readSample(stream, cancellable);
            } catch (error) {
                this._samplerFailed(error);
            }
        });
    }

    _samplerFailed(error) {
        if (error)
            logError(error, 'Mini Monitor');
        this._stopSampler();
        this._show(EMPTY_SAMPLE);
        this._retryId = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, 5, () => {
            this._retryId = 0;
            this._startSampler();
            return GLib.SOURCE_REMOVE;
        });
    }

    _stopSampler() {
        this._cancellable?.cancel();
        this._cancellable = null;
        this._process?.send_signal(15); // SIGTERM lets the sampler stop its GPU tools.
        this._process = null;
    }
};
