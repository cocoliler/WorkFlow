import { useEffect, useState } from 'react';
import { api } from './apiClient';
import { SidebarIcon } from './SidebarIcon';
import { useTheme } from './ThemeProvider';
import { paneCss, usePaneSize } from './PaneResize';

const categories = ['通用', '模型服务', 'Agent', '外观', '工作区', '数据'] as const;
type Category = typeof categories[number];
type ModelOptions = { real_configured: boolean; model: string };

export function GlobalSettings({ expanded, toggle }: { expanded: boolean; toggle: () => void }) {
  const { theme, changeTheme } = useTheme();
  const [category, select] = useState<Category>('通用');
  const [collapsed, setCollapsed] = useState(false);
  const [options, setOptions] = useState<ModelOptions | null>(null);
  const [modelError, setModelError] = useState('');
  const size = usePaneSize('workflow.width.settings', 240, 195, 370, 'right');
  useEffect(() => {
    if (category !== '模型服务') return;
    const controller = new AbortController();
    void api<{ id: string }[]>('/projects?limit=1', undefined, undefined, controller.signal).then(([project]) =>
      project ? api<ModelOptions>('/projects/' + project.id + '/planning-options', undefined, undefined, controller.signal) : null)
      .then(value => { if (!controller.signal.aborted) { setOptions(value); setModelError(''); } })
      .catch(cause => { if (!controller.signal.aborted) setModelError(cause.message); });
    return () => controller.abort();
  }, [category]);
  return <div className="settings-workspace deferred-workspace" data-collapsed={collapsed} style={paneCss('--context-width', size.width)}>
    <aside className="context-sidebar" aria-label="设置分类">
      <div className="sidebar-heading">{!collapsed && <strong>全局设置</strong>}
        <button type="button" className="sidebar-toggle" aria-label={collapsed ? '展开设置分类' : '收起设置分类'}
          aria-expanded={!collapsed} onClick={() => setCollapsed(!collapsed)}><SidebarIcon kind="panel" /></button></div>
      {!collapsed && <><nav aria-label="设置栏目">{categories.map(name => <button key={name} type="button"
        aria-current={category === name ? 'page' : undefined} onClick={() => select(name)}>{name}</button>)}</nav>
        {size.handle('调整设置侧栏宽度')}</>}
    </aside>
    <main className="settings-content">
      <h1>{category}</h1>
      {category === '通用' && <p>工作台通过本地 Web 服务运行。打开项目时恢复上次访问的工作区。</p>}
      {category === '模型服务' && <>
        {options && <p>规划模型 {options.model} · {options.real_configured ? '已配置服务端凭据' : '未配置服务端凭据'}</p>}
        {modelError && <p role="alert">{modelError}</p>}
        <p>模型和密钥由服务端环境配置。修改 <code>DISCUSSION_MODEL</code>、<code>FLOWSTUDIO_PM_MODEL</code> 或 <code>DEEPSEEK_API_KEY</code> 后重启本地服务。</p>
      </>}
      {category === 'Agent' && <p>讨论运行模式由服务端 <code>DISCUSSION_AGENT_MODE</code> 设置。各角色状态与协作记录在当前项目的讨论区查看。</p>}
      {category === '外观' && <label>界面主题<select value={theme} onChange={event => changeTheme(event.target.value === 'light' ? 'light' : 'dark')}>
        <option value="dark">深色</option><option value="light">浅色</option>
      </select></label>}
      {category === '工作区' && <label><input type="checkbox" checked={expanded} onChange={toggle} /> 展开全局功能栏文字</label>}
      {category === '数据' && <p>项目、规格和规划数据由本地 SQLite 保存。默认数据库为 <code>backend/.data/discussions.sqlite3</code>，
        可用 <code>DISCUSSION_DB</code> 指定，由 Windows 命令行备份工具生成快照。</p>}
    </main>
  </div>;
}
