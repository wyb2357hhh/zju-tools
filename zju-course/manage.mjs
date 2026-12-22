import {configure,toolsDir} from './runtime.mjs'
import {get} from './catalog.mjs'
import {modules} from './upstream/lib/cli.ts'
import {initProfile,readProfileAll} from './upstream/lib/profile/profile.ts'
import {promptAccount} from './upstream/lib/profile/input.ts'
import {redactText} from './upstream/lib/core/redact.mjs'
import path from 'node:path'
import fs from 'node:fs'

configure()
const [action,which,index='1']=process.argv.slice(2)
const specs={zju:'zju',webvpn:'webvpn',mail:'mail',lab:'lab',buddy:'tyys_buddy'}
try{
  if(action==='status'){
    const p=readProfileAll()
    const accounts=Object.fromEntries(Object.entries(specs).map(([k,prefix])=>[k,!!p[prefix+'_password']]))
    console.log(JSON.stringify({accounts,transport:p.transport||'webvpn',media:fs.existsSync(path.join(toolsDir,'ffmpeg.exe'))}))
  }else if(action==='login'&&Object.hasOwn(specs,which)){
    if(!/^[1-9][0-9]?$/.test(index)||which!=='buddy'&&index!=='1') throw Error('无效账号序号')
    const values=await promptAccount(which,Number(index))
    if(!Object.entries(values).some(([k,v])=>k.includes('password')&&v)) throw Error('未保存空密码')
    initProfile(values)
    console.log('已更新本机加密配置。')
  }else if(action==='transport'&&['direct','webvpn'].includes(which)){
    initProfile({transport:which});console.log('已保存校内服务访问方式。')
  }else if(action==='setup'&&['asr','ppt','media','venue'].includes(which)){
    if(which==='venue') await modules.tyys.commands.venue.children.setup.run({},[])
    else await modules.zhiyun.commands.setup.run({component:which,engine:'sensevoice',cpu:true},[])
    console.log('本地组件就绪。')
  }else if(action==='check'&&['asr','ppt','media','venue'].includes(which)){
    const result=which==='venue'?await get('tyys.venue.check').command.run({},[]):await get('zhiyun.check').command.run({component:which,device:'cpu'},[])
    console.log(JSON.stringify(result))
  }else {
    console.log('status | login zju|webvpn|mail|lab|buddy [序号] | transport direct|webvpn | setup 或 check media|asr|ppt|venue')
    process.exitCode=2
  }
}catch(e){
  console.error(redactText(e.message));process.exitCode=1
}
