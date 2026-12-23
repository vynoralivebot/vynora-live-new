(()=>{
let id=null,joined=false,remote=false,asked=null,busy=false;
const post=(a,q='')=>api(`/api/calls/${id}/${a}${q}`,{method:'POST'});
const stop=async()=>{id=null;joined=remote=false;await cleanupAgora(true);$('callScreen').classList.remove('show');refreshUser()};
window.openBooking=async h=>{try{const c=await api('/api/calls/start/'+h,{method:'POST'});id=c._id;show(c)}catch(e){toast('❌ '+e.message)}};
window.endCurrentCall=window.leaveCall=async()=>{try{if(id)await post('end')}catch(e){toast(e.message)}await stop()};
function show(c){$('callScreen').classList.add('show');$('callName').textContent='Vynora Call';$('callState').textContent=c.status;
  const s=c.started_at?Math.max(0,Math.floor(Date.now()/1000)-c.started_at):0;
  $('callTimer').textContent=String(s/60|0).padStart(2,'0')+':'+String(s%60).padStart(2,'0')}
async function join(){joined=true;try{const t=await post('token');await ensureAgoraSDK();
  agoraClient=AgoraRTC.createClient({mode:'rtc',codec:'vp8'});
  agoraClient.on('user-published',async(u,type)=>{await agoraClient.subscribe(u,type);if(type==='video')u.videoTrack.play('remoteVideo');else u.audioTrack.play();remote=true});
  agoraClient.on('user-left',()=>window.endCurrentCall());
  await agoraClient.join(t.appId,t.channel,t.token,t.uid);
  localTracks=await AgoraRTC.createMicrophoneAndCameraTracks();localTracks[1].play('localVideo');await agoraClient.publish(localTracks);
 }catch(e){toast('❌ '+e.message);await window.endCurrentCall()}}
setInterval(async()=>{if(busy||typeof me==='undefined'||!me)return;busy=true;try{
  const c=(await api('/api/calls/active')).call;
  if(!c){if(id)await stop()}else{
    id=c._id;
    if(c.status==='ringing'&&c.host_id===me.user_id){if(asked!==id){asked=id;await post(confirm(`Incoming call from ${c.user_id}. Accept?`)?'accept':'reject')}}
    else{show(c);if(c.status!=='ringing'){if(!joined)await join();if(id)await post('beat','?connected='+remote)}}}
 }catch(e){}busy=false},3000);
})();
