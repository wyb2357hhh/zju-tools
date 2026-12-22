import {resolveCommand,modules} from './upstream/lib/cli.ts'
import {validateOptions} from './upstream/lib/core/command.ts'

// Only explicitly reviewed leaves are callable. An upstream addition grants no access.
const routes = {
  zdbk: ['timetable exams grades student plan.view plan.list selection.context selection.courses selection.search selection.sections selection.selected selection.credits', '', 'selection.select'],
  chalaoshi: ['search teacher course'],
  xuezai: ['todos course.list course.view material.list homework.list homework.view rollcall.status rollcall.history','material.download homework.download homework.attachments'],
  zhiyun: ['search.courses search.lessons search.resources search.subtitles live.status live.text check','download live.start live.stop trans.audio trans.ppt'],
  lab: ['timetable grades courses labs selected notices','','select'],
  notice: ['list view new sources'],
  sztz: ['credits activity.list activity.new activity.mine projects notices'],
  tyys: ['rollcall.status rollcall.history venue.list venue.notice venue.order.list venue.check','','venue.book venue.order.cancel'],
  mail: ['check folders message.list message.view','message.download','message.send message.reply']
}
const systems=Object.keys(routes)
const privateOpts = new Set(['confirm','force','max-fee','content-file'])
const notes = {
  'tyys.venue.book':'按指定场次和同伴预约。只允许零元确认，收费订单留待手动付款。日期用 YYYY-MM-DD。',
  'tyys.venue.order.cancel':'取消一笔日期、时间、场馆明确的本人订单，收费订单不自动取消。',
  'zdbk.selection.select':'按唯一教学班号新增志愿。已选上或预置课不改选。保存后可能仍待筛选。',
  'mail.message.send':'向指定收件人发信，content 为必填纯文本。先预览并征得发信授权。',
  'mail.message.reply':'回复指定邮件，content 为必填纯文本。先预览并征得发信授权。'
}
export const catalog=new Map()
for(const [system,groups] of Object.entries(routes)) {
  for (const [i,entries] of groups.entries()) for(const leaf of entries.split(' ').filter(Boolean)) {
    const op=system+'.'+leaf
    const {command,rest}=resolveCommand(op.split('.'))
    if(!command?.options || command.hidden || rest.length) throw Error('不兼容命令 '+op)
    const kind=['query','local','write'][i]
    const options=Object.fromEntries(Object.entries(command.options).filter(([key])=>!privateOpts.has(key) && !(kind==='write'&&key==='dry-run')))
    if(kind==='write'&&system==='mail') options.content={...options.content,required:true}
    if(op==='zdbk.selection.select') options.section={...options.section,required:true}
    const description=notes[op] || command.help.replace(/^(?:(?:\[--[^\]]+\]|--\S+(?: (?:VALUE|N))?)\s*)+/,'').trim()
    catalog.set(op,{op,system,kind,command,options,description})
  }
}
export function get(op,kind) {
  const r=catalog.get(op)
  if(!r || (kind && kind!==r.kind)) throw Error('操作未接入或调用类型不符，请通过 zju_help 查看。')
  return r
}
export function checkedObject(x) {
  if(!x || typeof x!=='object' || Array.isArray(x) || Object.getPrototypeOf(x)!==Object.prototype) throw Error('参数须为 JSON 对象。')
  return x
}
export function parse(op,kind,args={}) {
  const r=get(op,kind)
  for(const [k,v] of Object.entries(checkedObject(args))) {
    if(!Object.hasOwn(r.options,k)) throw Error('不接受此参数，请查 zju_help。')
    if(!['string','boolean','number'].includes(typeof v) || (typeof v==='string' && v.includes('\0'))) throw Error('参数值只接受字符串、布尔或数字。')
  }
  const flags=validateOptions(r.options,args)
  if(op==='lab.select'&&!flags.cancel&&!flags.week) throw Error('选实验需要 week，退选使用 cancel=true。')
  if(op==='tyys.venue.book' && !(flags.sport || flags.venue)) throw Error('需指定 sport 或 venue。')
  if(kind==='write'&&op.startsWith('tyys.')&&!/^\d{4}-\d{2}-\d{2}$/.test(flags.date)) throw Error('请使用明确日期 YYYY-MM-DD。')
  if(op==='notice.view'&&flags.url) for (const addr of flags.url.split('|')) {
    const u=new URL(addr.trim())
    if(!/^https?:$/.test(u.protocol)||u.username||u.password||!/(^|\.)zju\.edu\.cn$/i.test(u.hostname)) throw Error('通知只接受浙大站点的链接。')
  }
  return flags
}
export function describe({module,op}={}) {
  if(op){
    const r=get(op)
    return {op,mode:r.kind,description:r.description,options:r.options}
  }
  if(module) {
    if(!systems.includes(module)) throw Error('此模块未接入。')
    return [...catalog.values()].filter(r=>r.system===module).map(r=>({op:r.op,mode:r.kind,required:Object.entries(r.options).filter(([,v])=>v.required).map(([k])=>k),description:r.description}))
  }
  return {modules:Object.fromEntries(systems.map(k=>[k,({zdbk:'课表、考试、成绩、学籍、培养方案、选课查询和新增志愿',xuezai:'待办、课件、作业查询及下载，点名只读',zhiyun:'查录播和字幕、下载、实时字幕和本地转写',sztz:'二三四课堂与活动查询',tyys:'考勤查询、场馆查询、预约及取消，无付费',mail:'浙大邮箱查询、附件、发信及回复'})[k]||modules[k].description])),operations:catalog.size,usage:'传 module 列该模块命令，传 op 查参数。用 query 查询，local 下载或处理，write 经 preview 后按授权 commit。CC98 用现有工具。'}
}
