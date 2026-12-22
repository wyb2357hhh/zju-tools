/** Typed CC98 commands from the installed ZJU library. One request per process.
 * No campus profile or account passwords. OAuth is owned by the Python parent.
 */
import {createCc98Commands} from '../zju-course/upstream/lib/cc98/cli.ts'
import {Cc98Api,checkImages,API_BASE} from '../zju-course/upstream/lib/cc98/api.ts'
import {requirements,parseTopicIds} from '../zju-course/upstream/lib/cc98/index.ts'
import {openContext} from '../zju-course/upstream/lib/webvpn/transport.ts'
import {validateOptions} from '../zju-course/upstream/lib/core/command.ts'
import {fileJournal} from '../zju-course/upstream/lib/core/journal.ts'
import {redactText} from '../zju-course/upstream/lib/core/redact.mjs'
import {AuthExpired,ZjuError,ConfigError} from '../zju-course/upstream/lib/core/errors.ts'
import {createHash} from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

const writeOps=new Set(['board.post','topic.reply','topic.favorite','floor.like','floor.rate','floor.edit','private-message.send','account.signin'])
const readOps=new Set(['hot','search','user','board.list','board.topics','board.tags','topic.view','floor.rating-reasons','floor.original','private-message.list','private-message.view','account.overview','account.topics','account.posts','account.history','account.favorites','account.following','account.feed','account.notifications','account.signin-month'])
const local=new Set(['session.status','session.login','session.logout'])
const names=[...readOps,'topic.download',...writeOps,...local]
const mode=op=>writeOps.has(op)||op==='session.logout'?'write':op==='topic.download'?'download':'query'
process.env.ZJU_ALLOW_WRITE='0'
process.env.ZJU_DEBUG='0'
let request, expired=false, mutationStarted=false
async function open(){
  if(!request.access)throw new ConfigError('需要登录')
  const ctx=await openContext(requirements,{transport:'direct',timeout:20000})
  const fetch=ctx.fetch
  ctx.fetch=(url,o)=>{
    if(new URL(url).origin!==API_BASE || (request.action!=='commit' && o?.method!=='GET'))
      throw new ConfigError('请求超出当前操作范围')
    if(o?.method!=='GET')mutationStarted=true
    return fetch(url,o)
  }
  ctx.resolve=url=>{
    const u=new URL(url)
    if(!['http:','https:'].includes(u.protocol)||u.hostname!=='file.cc98.org'||u.username||u.password||u.port)
      throw new ConfigError('下载仅允许 file.cc98.org')
    u.protocol='https:'
    return u.href
  }
  const auth={authorization:async fresh=>{
    if(fresh){expired=true;throw new AuthExpired('cc98')}
    return 'Bearer '+request.access
  }}
  const api=new Cc98Api(ctx,auth)
  if(request.action==='commit'){
    const sink=fileJournal('cc98')
    // Never journal private messages, post text, tokens or images.
    api.journalSink={file:sink.file,append:({at,action,stage})=>sink.append({at,action,stage})}
  }
  return {ctx,api,auth,account:{username:request.label,index:request.number},close:()=>ctx.close()}
}
const commands=createCc98Commands(open)
function spec(op){
  if(!names.includes(op)) throw new ConfigError('未接入的命令')
  const [p,k]=op.split('.')
  const cmd=k?commands[p].children[k]:commands[p]
  const {confirm,account,...options}=cmd.options
  if(op==='session.login') {
    options.alias={description:'新授权的本机账号别名，可选。'}
    options.interactive={type:'boolean',description:'打开本机 OAuth 监听，重新授权。'}
    options.fresh={type:'boolean',description:'立即续期现有 OAuth 授权。'}
  }
  let description=cmd.help.replace(/^(?:(?:\[--[^\]]+\]|--\S+(?: (?:VALUE|N))?)\s*)+/,'').trim()
  if(op==='account.signin'){
    description='签到，all=true 依次签到所有本机 OAuth 账号'
    options.all={type:'boolean',description:'依次签到所有本机 OAuth 账号'}
  }
  if(op==='topic.download')description='下载某一楼的全部图片、视频、附件或单个 file.cc98.org 文件。按账号存到本机，返回路径。'
  if(op==='session.login')description='建立或刷新本机 OAuth 授权，首次使用需在浏览器授权'
  if(op==='session.status')description='本机账号及授权状态，不访问论坛'
  if(op==='session.logout')description='清除选定账号的本机授权，all=true 清除所有账号'
  return {cmd,options,description,op,mode:mode(op)}
}
function files(flags){
  if(!flags.image)return []
  const paths=flags.image.split(/[|｜]/).map(x=>x.trim()).filter(Boolean)
  if(paths.some(p=>!path.isAbsolute(p)||/^[\\/]{2}/.test(p)))throw new ConfigError('请使用本机图片绝对路径')
  return checkImages(paths).map(f=>({...f,sha256:createHash('sha256').update(fs.readFileSync(f.path)).digest('hex')}))
}
async function run({action,op,args={},images}){
  if(action==='help'){
    if(op){const {cmd,...info}=spec(op);return info}
    return names.map(name=>{
      const {mode,options,description}=spec(name)
      return {op:name,mode,required:Object.keys(options).filter(k=>options[k].required),description}
    })
  }
  const item=spec(op)
  if(Object.values(args).some(v=>!['string','boolean','number'].includes(typeof v)))throw new ConfigError('只接受简单参数')
  const flags=validateOptions(item.options,args)
  if(local.has(op))throw new ConfigError('会话由本机 OAuth 管理')
  if(item.mode==='write'){
    if(!['preview','commit'].includes(action)||flags.all)throw new ConfigError('写操作需要单独授权')
    const fspec=files(flags)
    if(['board.post','topic.reply','private-message.send'].includes(op)&&!flags.content?.trim()&&!fspec.length)
      throw new ConfigError('正文和图片至少填写一项')
    if(['topic.reply','topic.favorite'].includes(op)){
      const ids=parseTopicIds(flags.id)
      if(ids.length!==1)throw new ConfigError('仅接受一个目标帖子')
      flags.id=String(ids[0])
    }
    if(action==='preview')return {args:flags,images:fspec}
    if(JSON.stringify(fspec)!==JSON.stringify(images))throw new ConfigError('预览后图片已变化，未执行')
    process.env.ZJU_ALLOW_WRITE='1'
    flags.confirm=true
  }else if(item.mode!==action)throw new ConfigError('操作类型不符')
  return item.cmd.run(flags,[])
}

let output
try {
  let input=''
  process.stdin.setEncoding('utf8')
  for await(const chunk of process.stdin)input+=chunk
  request=JSON.parse(input)
  if(request.number)process.env.ZJU_DATA_DIR=path.join(process.env.LOCALAPPDATA,'CC98-Codex','data',String(request.number))
  output={ok:true,data:await run(request)}
}catch(e){
  const known=e instanceof ZjuError
  output={ok:false,expired,code:known?e.code:'ERROR',
    message:known?redactText(e.message).slice(0,460):'CC98 命令执行失败，请核对参数和连接。',
    ...(known&&Array.isArray(e.detail?.candidates)?{candidates:e.detail.candidates.slice(0,12)}:{}),
    ...(mutationStarted?{outcome:'unknown',note:'写请求可能已经生效，请核对结果，勿直接重试。'}:{})}
}
const result=JSON.stringify(output)
process.stdout.write(request?.access&&result.includes(request.access)?'{"ok":false,"message":"已拦截敏感响应"}':result)
