/**
 * 文件名称：collect_page.js
 * 功能说明：读取文档目录或完整单页原理图/PCB 数据及官方网表。
 * 主要输入：__CLI__.args 的工程身份、kind、document。
 * 主要输出：原始图元、全部器件引脚、网表、参数、规则、DRC 与采集错误。
 * 外部依赖：嘉立创官方 eda API。
 * 副作用：打开并切换图页，恢复原页面；DRC 更新内存检查结果；不保存工程、不重建覆铜。
 */
const args = __CLI__.args;
const result = { errors: [], sources: {}, cleanup: [] };
async function read(name, source, action) {
    try {
        const value = await action();
        if (value === undefined || value === null) throw new Error('接口返回缺失数据');
        // 显式序列化保留官方对象自身字段，避免方法与实例在 CLI 边界丢失。
        result.sources[name] = { api: source, status: 'success' };
        return JSON.parse(JSON.stringify(value));
    } catch (error) {
        const item = { operation: source, object: name, message: error?.message === '接口返回缺失数据'
            ? '接口返回缺失数据，请核对该页配置' : '读取失败，请在官方客户端复核接口及对象' };
        result.errors.push(item);
        result.sources[name] = { api: source, status: 'failed' };
        return null;
    }
}
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
const project = await eda.dmt_Project.getCurrentProjectInfo();
if (project?.uuid !== args.expectedProjectUuid) throw new Error('工程身份不匹配');
if (!Array.isArray(pcbs) || !Array.isArray(pages)) throw new Error('文档目录读取失败');
if (pcbs.some(p => p.parentProjectUuid !== args.expectedProjectUuid)) {
    throw new Error('工程身份不匹配，请核对会话和配置');
}
if (args.kind === 'catalog') {
    return { pcbs, pages, project };
}
const documents = args.kind === 'pcb' ? pcbs : pages;
if (!documents.some(p => p.uuid === args.document.uuid)) throw new Error('目标图页不在当前工程');
const original = await eda.dmt_SelectControl.getCurrentDocumentInfo();
const tree = await eda.dmt_EditorControl.getSplitScreenTree();
if (!tree) throw new Error('无法取得原标签状态');
const existing = new Set();
function collect(node) {
    for (const tab of node.tabs ?? []) existing.add(tab.tabId);
    for (const child of node.children ?? []) collect(child);
}
collect(tree);
let tab;
try {
    tab = await eda.dmt_EditorControl.openDocument(args.document.uuid);
    const current = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    if (current?.uuid !== args.document.uuid || current.parentProjectUuid !== args.expectedProjectUuid) {
        throw new Error('工程或图页身份不匹配');
    }
    result.document = current;
    result.kind = args.kind;
    const prefix = args.kind === 'pcb' ? 'pcb' : 'sch';
    const componentApi = eda[prefix + '_PrimitiveComponent'];
    result.components = await read('components', prefix + '_PrimitiveComponent.getAll', async () => {
        const values = await componentApi.getAll();
        if (!Array.isArray(values)) throw new Error('器件接口未返回数组');
        return values;
    });
    result.componentPins = {};
    for (const component of result.components ?? []) {
        result.componentPins[component.primitiveId] = await read(
            'pins:' + component.primitiveId, prefix + '_PrimitiveComponent.getAllPinsByPrimitiveId',
            async () => {
                const pins = await componentApi.getAllPinsByPrimitiveId(component.primitiveId);
                if (!Array.isArray(pins)) throw new Error('引脚接口未返回数组');
                return pins;
            });
    }
    result.netlist = await read('netlist', prefix + '_ManufactureData.getNetlistFile(JLCEDA)', async () => {
        const file = await eda[prefix + '_ManufactureData'].getNetlistFile('snapshot', 'JLCEDA');
        if (!file) throw new Error('网表文件缺失');
        const data = JSON.parse(await file.text());
        if (!data.components || Array.isArray(data.components) || typeof data.components !== 'object'
            || data.projectId !== args.expectedProjectUuid) {
            throw new Error('网表格式或工程身份不匹配');
        }
        return data;
    });
    result.nets = await read('nets', prefix + '_Net.getAllNets', () => eda[prefix + '_Net'].getAllNets());
    result.drc = await read('drc', prefix + '_Drc.check', () => eda[prefix + '_Drc'].check(true, false, true));
    result.geometry = {};
    const types = args.kind === 'pcb'
        ? ['Line', 'Arc', 'Via', 'Pad', 'Pour', 'Poured', 'Region', 'Fill']
        : ['Wire'];
    for (const type of types) {
        result.geometry[type] = await read(type, prefix + '_Primitive' + type + '.getAll',
            () => eda[prefix + '_Primitive' + type].getAll());
    }
    if (args.kind === 'pcb') {
        for (const [name, api] of [
            ['layers', 'pcb_Layer.getAllLayers'],
            ['copperLayers', 'pcb_Layer.getTheNumberOfCopperLayers'],
            ['physicalStack', 'pcb_Layer.getCurrentPhysicalStackingConfiguration'],
            ['ruleConfiguration', 'pcb_Drc.getCurrentRuleConfiguration'],
            ['netRules', 'pcb_Drc.getNetRules'], ['regionRules', 'pcb_Drc.getRegionRules'],
        ]) {
            const [group, method] = api.split('.');
            result[name] = await read(name, api, () => eda[group][method]());
        }
    }
    const after = await eda.dmt_SelectControl.getCurrentDocumentInfo();
    if (after?.uuid !== current.uuid || after.parentProjectUuid !== args.expectedProjectUuid) {
        delete result.document;
        throw new Error('图页发生变化');
    }
} catch (error) {
    result.errors.push({ operation: 'collect_page', object: args.document.uuid, message: '采集失败，请检查当前工程与图页' });
} finally {
    if (tab && !existing.has(tab)) {
        try {
            const closed = await eda.dmt_EditorControl.closeDocument(tab);
            result.cleanup.push({ tab, closed });
            if (!closed) throw new Error('关闭新开标签失败');
        } catch (error) {
            result.errors.push({ operation: 'closeDocument', object: tab, message: String(error) });
        }
    }
    if (original?.tabId) {
        try {
            result.restored = await eda.dmt_EditorControl.activateDocument(original.tabId);
            if (!result.restored) throw new Error('原页面恢复失败');
        } catch (error) {
            result.errors.push({ operation: 'activateDocument', object: original.tabId, message: String(error) });
        }
    }
}
return result;
