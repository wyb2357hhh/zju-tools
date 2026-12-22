import {createHash,randomUUID} from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import {profile,root,home} from './runtime.mjs'
import {get,parse} from './catalog.mjs'
import {redactText,SECRET_KEYS} from './upstream/lib/core/redact.mjs'
import {targetDate,timeRange} from './upstream/lib/tyys/venue.ts'

export function clean(value) {
  if(typeof value==='string') return redactText(value)
  if(Array.isArray(value)) return value.map(clean)
  if(value && typeof value==='object') return Object.fromEntries(Object.entries(value)
    .filter(([k])=>!SECRET_KEYS.test(k)&&!['journalFile','userModel','profileFile'].includes(k)).map(([k,v])=>[k,clean(v)]))
  return value
}
export function failure(e,op,mutating=false) {
  const result={ok:false,op,code:e.code||'ERROR',message:redactText(e.message||'调用失败').slice(0,600)}
  if(e.hint) result.hint=redactText(e.hint).slice(0,450)
  if(e.detail?.candidates) result.candidates=clean(e.detail.candidates)
  if(e.detail?.result) result.result=clean(e.detail.result)
  if(e.detail?.status)result.status=clean(e.detail.status)
  if(e.code==='BAD_RESPONSE' && e.detail?.body?.trim()==='null' && op?.startsWith('zdbk.selection.')) {
    result.message='教务网选课接口返回 null，无法核实记录。请核对选课开放时间、指定学期的学生课表和学分汇总。'
  }
  if(mutating) result.reminder='若未确认结果，先回查本人记录，不自动重发。'
  return result
}
function fileHash(f){
  const stat=fs.statSync(f)
  if(!stat.isFile()||stat.size>10*1024*1024)throw Error('附件不是文件或超过 10 MB。')
  return createHash('sha256').update(fs.readFileSync(f)).digest('hex')
}
function fingerprint(a) {
  return createHash('sha256').update(JSON.stringify(a)).digest('hex')
}
function checkPaths(op,args) {
  for (const raw of [args['out-dir'],...String(args.file||'').split('|')]) {
    if(!raw || (op==='xuezai.homework.attachments' && raw===args.file)) continue
    if(!path.isAbsolute(raw.trim()) || /^[\\/]{2}/.test(raw.trim())) throw Error('文件及下载目录请使用本机绝对路径。')
    const p=path.resolve(raw.trim())
    const target=fs.existsSync(p)?fs.realpathSync(p):p
    for(const dir of [path.join(root,'data','sessions'),path.join(root,'data','journal'),path.join(home,'upstream'),profile]) {
      const rel=path.relative(dir,target)
      if(!rel||(!rel.startsWith('..')&&!path.isAbsolute(rel))) throw Error('不允许将本地会话、配置或依赖文件作为参数。')
    }
  }
}
export function withWriteFlags(op,flags){
  get(op,'write')
  return {...flags,confirm:true,...(op==='tyys.venue.book'?{'max-fee':'0'}:{})}
}
// No mutable global switch across concurrent tools. Calls from the adapter are serialized.
export async function invoke(op,flags,write=false) {
  const {command,kind}=get(op)
  if(write && kind!=='write')throw Error('不支持执行此操作。')
  if(!write && kind==='write' && flags['dry-run']!==true)throw Error('只能预览该操作。')
  process.env.ZJU_ALLOW_WRITE=write?'1':'0'
  try{return await command.run(flags,[])}
  finally{process.env.ZJU_ALLOW_WRITE='0'}
}
export async function prepare(op,flags,run=invoke){
  if(op==='zdbk.selection.select'){
    const p=await run(op,{...flags,'dry-run':true})
    if(p.target?.section!==flags.section)throw Error('未核实目标教学班。')
    if(p.verified)return {skip:true,view:{message:'已有相同教学班，不重复提交。',target:p.target}}
    const clash=p.choices?.find(t=>t.state==='已选上' && t.code===p.target.code)
    if(clash)throw Error('已有同一课程的确定教学班。当前接入不改动已选或预置课程。')
    return {view:{target:p.target,message:p.message},state:p.choices?.map(x=>[x.section,x.order,x.state])}
  }
  if(op.startsWith('mail.')){
    const view=await run(op,{...flags,'dry-run':true})
    if(view.status!=='preview')throw Error('邮件预览未确认。')
    delete view.message
    return {view,state:flags.file?.split('|').map(f=>fileHash(f.trim()))}
  }
  if(op.startsWith('tyys.')){
    const book=op==='tyys.venue.book'
    targetDate(flags.date,Date.now(),book)
    timeRange(flags.time)
    return {view:{...flags,action:book?'预约场馆，收费订单保留待支付，只做零元确认':'取消指定预约，收费订单不自动取消'}}
  }
  if(op==='lab.select')return {view:{...flags,action:flags.cancel?'退实验':'选实验'}}
  throw Error('不支持预览。')
}

export class Operations {
  #pending=new Map()
  constructor(run=invoke,now=Date.now,identity=()=>fs.existsSync(profile)?fileHash(profile):'none'){
    this.run=run;this.now=now;this.identity=identity
  }
  async request(mode,op,args){
    const flags=parse(op,mode,args)
    checkPaths(op,flags)
    if(mode!=='write') {
      const data=await this.run(op,flags)
      return {ok:true,op,at:new Date().toISOString(),data:clean(data)}
    }
    const identity=this.identity()
    const preview=await prepare(op,flags,this.run)
    if(preview.skip)return {ok:true,op,status:'already_saved',data:clean(preview.view)}
    const now=this.now()
    for(const [id,p] of this.#pending) if(p.expires<=now) this.#pending.delete(id)
    if(this.#pending.size>=20) this.#pending.delete(this.#pending.keys().next().value)
    const id=randomUUID(),expires=now+10*60*1000
    this.#pending.set(id,{op,flags,expires,identity,hash:fingerprint(preview)})
    return {ok:true,op,status:'preview',previewId:id,expiresAt:new Date(expires).toISOString(),data:clean(preview.view),message:'未执行。仅在用户已明确授权该操作后提交。'}
  }
  async commit(previewId,authorized) {
    if(authorized!==true)throw Error('需要当前任务的明确操作授权。')
    const p=this.#pending.get(previewId)
    this.#pending.delete(previewId)
    if(!p||p.expires<=this.now())throw Error('预览无效、已使用或已过期，先回查已有结果。')
    if(p.identity!==this.identity())throw Error('账号配置已更改，请重新预览。')
    const current=await prepare(p.op,p.flags,this.run)
    if(current.skip)return {ok:true,op:p.op,status:'already_saved',data:clean(current.view)}
    if(p.expires<=this.now()||fingerprint(current)!==p.hash)throw Error('预览过期或目标已变化，未提交。')
    try{
      const data=await this.run(p.op,withWriteFlags(p.op,p.flags),true)
      return {ok:true,op:p.op,data:clean(data)}
    }catch(e){return failure(e,p.op,true)}
  }
}
