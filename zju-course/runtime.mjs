import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import {fileURLToPath} from 'node:url'
export const home=path.dirname(fileURLToPath(import.meta.url))
export const root=path.join(process.env.LOCALAPPDATA || path.join(os.homedir(),'.local','share'),'CodexZju')
export const data=path.join(root,'data')
export const profile=path.join(root,'profile.env')
export const toolsDir=path.join(data,'tools')
export function configure(){
  // Do not inherit a different account, a global write switch or remote compute settings.
  for(const name of Object.keys(process.env)) if(/^(ZJU_|WEBVPN_|TYYS_|MAIL_(USERNAME|PASSWORD)|LAB_(USERNAME|PASSWORD)|CC98_(USERNAME|PASSWORD))/i.test(name)) delete process.env[name]
  Object.assign(process.env,{ZJU_ALLOW_WRITE:'0',ZJU_DEBUG:'0',ZJU_PROFILE:profile,ZJU_DATA_DIR:data,ZJU_ASR_DEVICE:'cpu',PYTHONUTF8:'1'})
  const bin=path.join(toolsDir,'runtime','Scripts')
  process.env.PATH=[bin,path.dirname(process.execPath),process.env.PATH].join(path.delimiter)
  const ff=path.join(toolsDir,'ffmpeg.exe')
  if(fs.existsSync(ff)) process.env.FFMPEG_PATH=ff
  process.chdir(home)
}
