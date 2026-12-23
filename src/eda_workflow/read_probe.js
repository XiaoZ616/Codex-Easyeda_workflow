/**
 * 文件名称：read_probe.js
 * 功能说明：在已绑定会话中探测原理图和 PCB 的只读对象访问能力。
 * 主要输入：__CLI__.args.expectedProjectUuid。
 * 主要输出：工程身份、各图页对象计数、代表对象及页面恢复结果。
 * 外部依赖：嘉立创 eda 命令空间 API。
 * 副作用：打开图页、切换焦点，结束时关闭本次新开标签并恢复原页面；不调用保存或编辑 API。
 */
const expected = __CLI__.args.expectedProjectUuid;
const original = await eda.dmt_SelectControl.getCurrentDocumentInfo();
const opened = [];
const result = { pages: [], cleanup: [], original: original ?? null };

async function readPage(document, kind) {
    const tab = await eda.dmt_EditorControl.openDocument(document.uuid);
    // openDocument 可复用已有标签。关闭操作仅针对调用前不存在的标签。
    if (!existingTabs.has(tab)) opened.push(tab);
    const current = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    if (current?.parentProjectUuid !== expected || current.uuid !== document.uuid) {
        throw new Error('工程或图页身份不匹配，请检查当前工程和配置');
    }
    const api = kind === 'pcb' ? eda.pcb_PrimitiveComponent : eda.sch_PrimitiveComponent;
    const components = await api.getAll();
    if (!Array.isArray(components)) throw new Error('器件接口未返回数组');
    const sample = [];
    for (const component of components.slice(0, 2)) {
        const id = component.getState_PrimitiveId();
        const pins = await api.getAllPinsByPrimitiveId(id);
        if (!Array.isArray(pins)) throw new Error('引脚/焊盘接口未返回数组');
        sample.push({ id, designator: component.getState_Designator(),
            pinCount: pins.length, firstPin: pins[0] ?? null });
    }
    const page = { kind, document: current, name: document.name,
        componentCount: components.length, sample, status: 'success' };
    if (kind === 'pcb') {
        page.geometry = {};
        for (const [name, api] of [
            ['lines', eda.pcb_PrimitiveLine], ['vias', eda.pcb_PrimitiveVia],
        ]) {
            try {
                const items = await api.getAll();
                if (!Array.isArray(items)) throw new Error('接口未返回数组');
                page.geometry[name] = { status: 'success', count: items.length,
                    sample: items[0] ?? null };
            } catch (error) {
                page.geometry[name] = { status: 'failed', message: String(error) };
            }
        }
        try {
            page.geometry.copperLayers = await eda.pcb_Layer.getTheNumberOfCopperLayers();
        } catch (error) {
            page.geometry.layerError = String(error);
        }
    }
    return page;
}

// 不假设标签分屏树的形状。先读取每个分屏的标签列表，再保留已存在的 tabId。
const existingTabs = new Set();
const tree = await eda.dmt_EditorControl.getSplitScreenTree();
if (!tree) throw new Error('无法取得原标签状态，请检查编辑器连接后重试');
function collectTabs(node) {
    for (const tab of node.tabs ?? []) existingTabs.add(tab.tabId);
    for (const child of node.children ?? []) collectTabs(child);
}
collectTabs(tree);
if (original?.tabId) existingTabs.add(original.tabId);

try {
    const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
    const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
    if (!Array.isArray(pcbs) || !Array.isArray(pages)) throw new Error('文档列表无效');
    if (!pcbs.length || pcbs.some(page => page.parentProjectUuid !== expected)) {
        throw new Error('工程身份不匹配或缺少 PCB；请核对会话和预期 UUID');
    }
    result.projectUuid = expected;
    for (const [kind, documents] of [['schematic', pages], ['pcb', pcbs]]) {
        for (const document of documents) {
            try {
                result.pages.push(await readPage(document, kind));
            } catch (error) {
                result.pages.push({ kind, uuid: document.uuid, status: 'failed', message: String(error) });
            }
        }
    }
} catch (error) {
    result.error = String(error);
} finally {
    for (const tab of opened.reverse()) {
        try {
            result.cleanup.push({ tab, closed: await eda.dmt_EditorControl.closeDocument(tab) });
        } catch (error) {
            result.cleanup.push({ tab, error: String(error) });
        }
    }
    if (original?.tabId) {
        try {
            result.restored = await eda.dmt_EditorControl.activateDocument(original.tabId);
        } catch (error) {
            result.restoreError = String(error);
        }
    }
}
return result;
