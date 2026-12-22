import {createInterface} from 'node:readline'
import {randomUUID} from 'node:crypto'
import {pathToFileURL} from 'node:url'
import {configure} from './runtime.mjs'
import {describe,checkedObject} from './catalog.mjs'
import {Operations,failure} from './operations.mjs'

const string=description=>({type:'string',description})
const op=string('完整命令名，如 zdbk.timetable。先用 zju_help 查可用参数。')
const args={type:'object',description:'参数名和参数值组成的 JSON 对象。布尔选项用 true/false，连字符保留。',additionalProperties:{type:['string','boolean','number']}}
const tool=(name,description,properties,required=[],readOnlyHint=false)=>({
  name,description,inputSchema:{type:'object',properties,required,additionalProperties:false},
  annotations:{readOnlyHint}
})
export const tools=[
  tool('zju_help','浙大校园服务目录。无参数列出已启用模块，module 列命令，op 查必填项、类型和选项。无需登录。',{module:string('zdbk、chalaoshi、xuezai、zhiyun、lab、notice、sztz、tyys、mail'),op},[],true),
  tool('zju_query','查浙大教务、查老师、学在浙大、智云、实验课、通知、素拓、体艺或浙大邮箱。只接受目录中的 query 命令，不改远端业务。',{op,args},['op'],true),
  tool('zju_local','按请求下载资料、处理本地音视频或课件、开始或停止智云实时字幕。仅目录中的 local 命令，可能写本地文件。',{op,args},['op']),
  tool('zju_preview','只预览新增本科志愿、实验选退、场馆预约或取消、邮件发送或回复。返回一次性 previewId。预览不表示已获授权。',{op,args},['op'],true),
  tool('zju_commit','执行一项已明确授权且内容一致的预览。发信、回复须向用户展示预览并获准。不能退普通课、改序或付款，结果不明时先回查。',{previewId:string('同一会话十分钟内的一次性预览编号'),authorized:{type:'boolean',description:'仅当用户明确要求执行该项操作才为 true'}},['previewId','authorized']),
  tool('zju_more','只读取同一进程中较长结果的后续片段，不重发请求。',{cursor:string('上一段的 nextCursor')},['cursor'],true)
]
const pageSize=7500
const maxBytes=16*1024*1024
const pages=new Map()
function formatChunk(s,offset=0) {
  let end=Math.min(s.length,offset+pageSize)
  if(end<s.length&&/[\uD800-\uDBFF]/.test(s[end-1]))end--
  const page={fragment:s.slice(offset,end),from:offset,characters:s.length}
  if(end<s.length){
    const bytes=Buffer.byteLength(s)
    if(bytes>maxBytes)page.truncated='结果过大，请缩小查询范围。'
    else{
      let total=bytes
      const now=Date.now()
      for(const [id,item] of pages){if(now>=item.expiry)pages.delete(id);else total+=item.bytes}
      while(pages.size>=10||total>maxBytes){
        const oldest=pages.keys().next().value
        total-=pages.get(oldest).bytes;pages.delete(oldest)
      }
      page.nextCursor=randomUUID()
      pages.set(page.nextCursor,{s,offset:end,bytes,expiry:now+300000})
    }
  }
  return page
}
function response(obj) {
  const raw=JSON.stringify(obj)
  let text=raw
  if(raw.length>pageSize && !obj.fragment){
    const {ok,op,status,previewId}=obj
    text=JSON.stringify({ok,op,status,previewId,...formatChunk(raw)})
  }
  return {content:[{type:'text',text}],isError:obj.ok===false}
}
export function adapter(ops=new Operations()){
  return async (name,a={})=>{
    try{
      const t=tools.find(v=>v.name===name)
      if(!t)throw Error('未知工具。')
      checkedObject(a)
      const {properties,required}=t.inputSchema
      for(const k of Object.keys(a)){
        if(!Object.hasOwn(properties,k)||properties[k].type!==typeof a[k])throw Error('未知参数或参数类型错误。')
      }
      if(required.some(k=>!Object.hasOwn(a,k)))throw Error('缺少必填参数。')
      if(name==='zju_help')return response({ok:true,data:describe(a)})
      if(name==='zju_more'){
        const item=pages.get(a.cursor)
        pages.delete(a.cursor)
        if(!item||item.expiry<=Date.now())throw Error('结果已失效。不要用原写请求重试。')
        return response({ok:true,...formatChunk(item.s,item.offset)})
      }
      if(name==='zju_commit')return response(await ops.commit(a.previewId,a.authorized))
      const mode={zju_query:'query',zju_local:'local',zju_preview:'write'}[name]
      return response(await ops.request(mode,a.op,a.args))
    }catch(e){return response(failure(e,a?.op))}
  }
}
const rpcError=(id,code,message)=>({jsonrpc:'2.0',id,error:{code,message}})
export async function dispatch(req,call) {
  if(!req||req.jsonrpc!=='2.0'||typeof req.method!=='string')return rpcError(null,-32600,'Invalid Request')
  if(!Object.hasOwn(req,'id'))return
  const {method,id,params={}}=req
  if(!['number','string'].includes(typeof id))return rpcError(null,-32600,'Invalid id')
  if(params===null||typeof params!=='object'||Array.isArray(params))return rpcError(id,-32602,'Invalid params')
  let result
  if(method==='initialize'){
    const versions=['2025-11-25','2025-06-18','2025-03-26','2024-11-05']
    result={protocolVersion:versions.includes(params.protocolVersion)?params.protocolVersion:versions[0],
      capabilities:{tools:{listChanged:false}},serverInfo:{name:'zju',version:'1.0.0'}}
  }else if(method==='ping')result={}
  else if(method==='tools/list')result={tools}
  else if(method==='tools/call'){
    if(!tools.some(t=>t.name===params.name))return rpcError(id,-32602,'Unknown tool')
    result=await call(params.name,params.arguments)
  }else return rpcError(id,-32601,'Method not found')
  return {jsonrpc:'2.0',id,result}
}
async function main(){
  configure()
  const call=adapter()
  // One operation at a time, including revalidation and submitting its exact preview.
  const input=createInterface({input:process.stdin,crlfDelay:Infinity,terminal:false})
  for await(const line of input){
    if(!line.trim())continue
    let req,reply
    try{req=JSON.parse(line)}catch{reply=rpcError(null,-32700,'Parse error')}
    if(!reply){
      try{reply=await dispatch(req,call)}catch{reply=rpcError(req?.id??null,-32603,'Internal error')}
    }
    if(reply)process.stdout.write(JSON.stringify(reply)+'\n')
  }
}
if(process.argv[1] && pathToFileURL(process.argv[1]).href===import.meta.url)await main()
