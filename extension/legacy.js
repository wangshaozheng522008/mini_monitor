const {Clutter, Gio, GLib, St} = imports.gi;
const BoxPointer = imports.ui.boxpointer;
const Main = imports.ui.main;
const PanelMenu = imports.ui.panelMenu;
const PopupMenu = imports.ui.popupMenu;
const {getCurrentExtension} = imports.misc.extensionUtils;

function init() {
    const extension = getCurrentExtension();
    return new PerformanceMonitor(extension.uuid, extension.dir);
}
