(function() {
  "use strict";
  const $ = id => document.getElementById(id);
  const token = new URLSearchParams(location.hash.slice(1)).get("token") || "";
  let state = {sessions: [], artifacts: []}, revision = -1, activeId = "", currentAxis = "z";
  let drawFunctions = [], lastJob = 0, lastError = "", pollTimer = null;
  const actionButtons = ["open","demo","import-usb","analyze","full","compare","derive","scan","capture","export","marker-add","event-compare","harmonics"];
  function el(tag, text, className) {
    const node=document.createElement(tag);
    if(text!==undefined && text!==null) node.textContent=text;
    if(className) node.className=className;
    return node;
  }
  function number(id,optional=false) {
    const value=$(id).value.trim();
    if(optional && !value) return null;
    const n=Number(value);
    if(!value || !Number.isFinite(n)) throw new Error(`Enter a finite value for ${$(id).labels?.[0]?.textContent || id}.`);
    return n;
  }
  function fmt(n,digits=3) {
    if(n===null || n===undefined || !Number.isFinite(Number(n))) return "—";
    const x=Number(n);
    if(Math.abs(x)>=1e6 || (Math.abs(x)>0 && Math.abs(x)<0.001)) return x.toExponential(2);
    return x.toLocaleString(undefined,{maximumFractionDigits:digits});
  }
  function fail(message) { $("error").textContent=message; $("error").hidden=!message; }
  const active=()=>state.sessions.find(s=>s.id===activeId);
  const selection=()=>({start_s:number("start",true),end_s:number("end",true)});
  const config=()=>({nperseg:number("window-length"),window:$("window").value,overlap:number("overlap"),detrend:$("detrend").value,unit_mode:$("units").value});
  const artifactURL=id=>`/artifact/${encodeURIComponent(id)}?token=${encodeURIComponent(token)}`;
  async function api(path,body) {
    const response=await fetch(path,{method:body===undefined?"GET":"POST",
      headers:{"X-ContactMic-Token":token,...(body===undefined?{}:{"Content-Type":"application/json"})},
      ...(body===undefined?{}:{body:JSON.stringify(body)}),cache:"no-store"});
    const result=await response.json();
    if(!response.ok) throw new Error(result.error || `Local request failed (${response.status})`);
    return result;
  }
  async function submit(action,body) { fail("");lastError="";await api(`/api/${action}`,body);clearTimeout(pollTimer);await poll(); }
  function button(id,handler) { $(id).addEventListener("click",async()=>{try{await handler();}catch(e){fail(e.message);}}); }
  function requireSession(){const view=active();if(!view)throw new Error("Open a recording first.");return view;}
  button("open",()=>submit("open",{path:$("open-path").value,allow_incomplete:$("allow-incomplete").checked,selection:selection(),analysis_config:config()}));
  button("import-usb",()=>submit("import-usb",{path:$("usb-bundle").value,allow_incomplete:$("allow-incomplete").checked,selection:selection(),analysis_config:config()}));
  button("demo",()=>submit("demo",{fixture:$("fixture").value,duration_s:number("demo-duration"),rate_hz:number("demo-rate"),seed:7,analysis_config:config()}));
  button("analyze",()=>submit("analyze",{session_id:requireSession().id,selection:selection(),analysis_config:config()}));
  button("full",()=>{$("start").value="";$("end").value="";return submit("analyze",{session_id:requireSession().id,selection:{},analysis_config:config()});});
  button("compare",()=>{if(state.sessions.length!==2)throw new Error("Open two recordings to compare them.");return submit("compare",{left:state.sessions[0].id,right:state.sessions[1].id});});
  button("export",()=>submit("export",{session_id:requireSession().id}));
  button("cancel",async()=>{await api("/api/cancel",{});clearTimeout(pollTimer);await poll();});
  button("derive",()=>{
    const sel=selection(),segment=number("listening-segment",true);
    if(segment!==null) sel.segment_id=segment;
    const dsp={axis:$("combine").value==="selected"?currentAxis:$("combine").value,
      highpass_hz:number("highpass"),lowpass_hz:number("lowpass",true),gain:number("gain"),
      fir_taps:number("filter-taps"),output_rate_hz:number("output-rate"),interpolate_gap_samples:number("interpolate")};
    const scale=number("full-scale",true);if(scale!==null)dsp.full_scale=scale;
    return submit("derive",{session_id:requireSession().id,selection:sel,dsp_config:dsp});
  });
  button("scan",()=>submit("scan",{transport:$("transport").value}));
  button("capture",()=>{
    const transport=$("transport").value;
    const request={operator_capture:true,axis:$("capture-axis").value,range_g:number("range"),policy:$("policy").value,
      duration_s:number("capture-duration"),note:$("capture-note").value,led_state:$("led").value,device:$("ble-device").value||null};
    if(transport==="usb")Object.assign(request,{serial:$("serial").value.trim(),port:$("cdc").value.trim(),audio_device:number("audio-index"),gain:1,high_pass:20});
    return submit(`capture-${transport}`,request);
  });
  $("transport").addEventListener("change",()=>{$("ble-fields").hidden=$("transport").value!=="ble";$("usb-fields").hidden=$("transport").value!=="usb";});
  button("marker-add",()=>{const view=requireSession();return submit("markers",{session_id:view.id,markers:[...view.markers,{time_s:number("marker-time"),label:$("marker-label").value,segment_id:null}]});});
  button("event-compare",()=>submit("events",{session_id:requireSession().id,axis:currentAxis}));
  button("harmonics",()=>submit("harmonics",{session_id:requireSession().id,axis:currentAxis,fundamental_hz:number("fundamental")}));
  $("active-session").addEventListener("change",()=>{activeId=$("active-session").value;syncControls();render();});
  $("axis").addEventListener("change",()=>{currentAxis=$("axis").value;render();});
  function table(headers,rows){
    const wrap=el("div",null,"table-wrap"),t=el("table"),head=el("thead"),tr=el("tr");
    headers.forEach(h=>tr.append(el("th",h)));head.append(tr);t.append(head);
    const body=el("tbody");rows.forEach(row=>{const r=el("tr");row.forEach(v=>r.append(el("td",v)));body.append(r);});
    t.append(body);wrap.append(t);return wrap;
  }
  function metric(label,value,units=""){const node=el("div");node.append(el("div",label,"metric-label"),el("div",value,"metric-value"),el("div",units,"metric-unit"));return node;}
  function setupCanvas(canvas){
    const w=Math.max(220,canvas.clientWidth),h=canvas.clientHeight||175,ratio=Math.min(2,devicePixelRatio||1);
    canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);
    const ctx=canvas.getContext("2d");ctx.setTransform(ratio,0,0,ratio,0,0);ctx.fillStyle="#101923";ctx.fillRect(0,0,w,h);ctx.font="10px Segoe UI, sans-serif";
    return{ctx,w,h,l:54,r:14,t:10,b:28};
  }
  function frame(canvas,xmin,xmax,ymin,ymax,xunits,yunits){
    const p=setupCanvas(canvas),{ctx,w,h,l,r,t,b}=p;
    if(!(xmax>xmin))xmax=xmin+1;
    if(!(ymax>ymin)){ymin-=1;ymax+=1;}
    p.x=value=>l+(value-xmin)/(xmax-xmin)*(w-l-r);
    p.y=value=>h-b-(value-ymin)/(ymax-ymin)*(h-b-t);
    p.value=pixel=>xmin+(pixel-l)/(w-l-r)*(xmax-xmin);
    p.xmin=xmin;p.xmax=xmax;
    ctx.strokeStyle="#273644";ctx.fillStyle="#8198aa";ctx.lineWidth=1;
    for(let i=0;i<=4;i++){
      const yy=t+(h-b-t)*i/4,xx=l+(w-l-r)*i/4;
      ctx.beginPath();ctx.moveTo(l,yy);ctx.lineTo(w-r,yy);ctx.stroke();
      ctx.textAlign="right";ctx.fillText(fmt(ymax-(ymax-ymin)*i/4,2),l-7,yy+3);
      ctx.textAlign="center";ctx.fillText(fmt(xmin+(xmax-xmin)*i/4,2),xx,h-b+16);
    }
    ctx.textAlign="right";ctx.fillText(xunits,w-r,h-1);ctx.textAlign="left";ctx.fillText(yunits,2,8);return p;
  }
  function noPlot(canvas,text){const{ctx,w,h}=setupCanvas(canvas);ctx.fillStyle="#94aabd";ctx.textAlign="center";ctx.fillText(text,w/2,h/2);}
  function waveform(canvas,data,view){
    const points=data.waveform||[];if(!points.length)return noPlot(canvas,"No valid observed samples in this selection");
    let xmin=Infinity,xmax=-Infinity,ymin=Infinity,ymax=-Infinity;
    for(const row of points){xmin=Math.min(xmin,row.t0_s);xmax=Math.max(xmax,row.t1_s);ymin=Math.min(ymin,row.min);ymax=Math.max(ymax,row.max);}
    const margin=(ymax-ymin)*0.08||1,p=frame(canvas,xmin,xmax,ymin-margin,ymax+margin,"s",view.analysis.source.units);
    const{ctx,l,r,t,b,w,h}=p;ctx.save();ctx.beginPath();ctx.rect(l,t,w-l-r,h-t-b);ctx.clip();
    ctx.strokeStyle="#6fdfca";ctx.lineWidth=1;let previous=null;
    for(const row of points){
      const xx=p.x((row.t0_s+row.t1_s)/2);
      ctx.beginPath();ctx.moveTo(xx,p.y(row.min));ctx.lineTo(xx,p.y(row.max));ctx.stroke();
      if(previous&&previous.segment===row.segment){ctx.beginPath();ctx.moveTo(p.x(previous.t1_s),p.y((previous.min+previous.max)/2));ctx.lineTo(p.x(row.t0_s),p.y((row.min+row.max)/2));ctx.stroke();}
      previous=row;
    }
    ctx.strokeStyle="#e7bb71";ctx.setLineDash([3,3]);for(const mark of view.markers){ctx.beginPath();ctx.moveTo(p.x(mark.time_s),t);ctx.lineTo(p.x(mark.time_s),h-b);ctx.stroke();}
    ctx.setLineDash([]);
    if(view.id===activeId){const start=Number($("start").value),end=Number($("end").value);if($("start").value&&$("end").value&&end>start){ctx.fillStyle="#8dbaff30";ctx.fillRect(p.x(start),t,p.x(end)-p.x(start),h-t-b);}}
    ctx.restore();canvas.plot=p;
  }
  function spectrum(canvas,data){
    const spec=data.spectrum,powers=spec.psd||[],freq=spec.frequency_hz||[];
    if(!powers.length)return noPlot(canvas,`Spectrum unavailable: ${spec.status.replaceAll("_"," ")}`);
    const db=powers.map(x=>10*Math.log10(Math.max(x,1e-30))),top=Math.max(...db),bottom=Math.max(Math.min(...db),top-100);
    const{ctx,x,y}=frame(canvas,0,freq[freq.length-1],bottom,top+3,"Hz","dB");
    ctx.strokeStyle="#8dbaff";ctx.lineWidth=1.3;ctx.beginPath();db.forEach((v,i)=>i?ctx.lineTo(x(freq[i]),y(Math.max(bottom,v))):ctx.moveTo(x(freq[i]),y(Math.max(bottom,v))));ctx.stroke();
    ctx.fillStyle="#e7bb71";data.peaks.slice(0,5).forEach(peak=>{ctx.beginPath();ctx.arc(x(peak.frequency_hz),y(10*Math.log10(Math.max(peak.psd,1e-30))),3,0,Math.PI*2);ctx.fill();});
  }
  function gramColor(v){
    const stops=[[15,26,38],[31,67,99],[44,122,144],[77,186,164],[178,224,140],[255,230,145]];
    const q=Math.max(0,Math.min(0.999999,v))*(stops.length-1),i=Math.floor(q),k=q-i;
    return`rgb(${stops[i].map((a,j)=>Math.round(a+k*(stops[i+1][j]-a))).join(",")})`;
  }
  function spectrogram(canvas,data){
    const gram=data.spectrogram;if(!gram.psd.length)return noPlot(canvas,"No admitted contiguous spectral windows");
    const half=data.spectrum.window_samples/data.spectrum.grid_rate_hz/2;
    const xmin=Math.min(...gram.time_s)-half,xmax=Math.max(...gram.time_s)+half,ymax=gram.frequency_hz.at(-1);
    const p=frame(canvas,xmin,xmax,0,ymax,"s","Hz"),{ctx,l,t,r,b,w,h}=p;
    let high=-300;gram.psd.forEach(col=>col.forEach(v=>{if(v>0)high=Math.max(high,10*Math.log10(v));}));
    const low=high-80,step=gram.frequency_hz.length>1?gram.frequency_hz[1]:1;
    ctx.save();ctx.beginPath();ctx.rect(l,t,w-l-r,h-t-b);ctx.clip();
    gram.psd.forEach((col,i)=>{const x0=p.x(gram.time_s[i]-half),x1=p.x(gram.time_s[i]+half);
      col.forEach((v,j)=>{const y0=p.y(gram.frequency_hz[j]+step/2),y1=p.y(gram.frequency_hz[j]-step/2);
        ctx.fillStyle=gramColor((10*Math.log10(Math.max(v,1e-30))-low)/80);ctx.fillRect(x0,y0,Math.max(1,x1-x0),Math.max(1,y1-y0));});
    });ctx.restore();
    const note=canvas.parentNode.querySelector(".plot-note");if(note)note.textContent=`${fmt(low,0)} to ${fmt(high,0)} dB re 1 ${gram.units}. Blank regions have no displayed valid window.`;
  }
  function plotNode(title,subtitle,className,draw){
    const panel=el("section",null,"plot"),heading=el("div",null,"plot-title");heading.append(el("strong",title),el("span",subtitle));
    const canvas=el("canvas",null,className);canvas.setAttribute("role","img");canvas.setAttribute("aria-label",title);
    panel.append(heading,canvas,el("div","","plot-note"));drawFunctions.push(()=>draw(canvas));return{panel,canvas};
  }
  function card(view){
    const article=el("article",null,"session-card"+(view.id===activeId?" active":"")),a=view.analysis,source=a.source,timing=a.timing;
    const axis=Object.hasOwn(a.axes,currentAxis)?currentAxis:Object.keys(a.axes)[0],data=a.axes[axis];
    const head=el("div",null,"card-header"),title=el("div",null,"card-title"),focus=el("button",view.id===activeId?"Active":"Focus");
    focus.addEventListener("click",()=>{activeId=view.id;syncControls();render();});title.append(el("h2",view.name),focus);
    head.append(el("div",source.kind==="synthetic"?"SYNTHETIC FIXTURE · SOFTWARE ONLY":`${source.kind.toUpperCase()} · ${source.signal_kind.replaceAll("_"," ").toUpperCase()}`,"badge"+(source.kind==="synthetic"?" synthetic":"")),title);
    head.append(el("div",`${source.physical_profile||"Profile not declared"} · ${source.timebase} · ${source.basis}`,"card-meta"));
    const rates=el("div",null,"rate-row");
    for(const[label,value]of[[source.kind==="synthetic"?"Declared synthetic rate":"Physical / declared source",source.source_rate_hz??source.nominal_source_rate_hz],["Analysis time grid",timing.analysis_rate_hz],[view.derived?"Derived listening output":"Transport audio output",view.derived?.diagnostics?.output_rate_hz??source.audio_rate_hz]]){
      const rate=el("div");rate.append(el("span",label),el("strong",fmt(value)),el("em",value?"Hz":"not declared"));rates.append(rate);}
    head.append(rates);article.append(head);
    if(!data){article.append(el("p","Evidence-only recording: no sample analysis is available.","card-meta"));return article;}
    const stats=data.statistics,units=source.units,metrics=el("div",null,"metrics");
    metrics.append(metric(`${axis.toUpperCase()} AC RMS`,fmt(stats.ac_rms),units),metric("Peak",fmt(stats.peak),units),
      metric("Dominant peak",fmt(data.peaks[0]?.frequency_hz),"Hz · bin estimate"),metric("Valid observations",fmt(timing.valid_rows,0),"samples"));article.append(metrics);
    const quality=el("div",null,"quality-strip");
    quality.append(el("span",`Source gaps: ${fmt(timing.source_missing_intervals,0)}`,timing.source_missing_intervals>0?"warning":""),
      el("span",`Invalid rows: ${fmt(timing.invalid_rows,0)}`,timing.invalid_rows?"warning":""),el("span",`Segments: ${fmt(timing.segments,0)}`),
      el("span",`Rails: ${fmt(stats.rail_samples,0)}`,stats.rail_samples?"warning":""));
    if(timing.generation_boundaries||timing.clock_resets)quality.append(el("span","Clock epochs share the display time axis","warning"));
    article.append(quality);
    const wave=plotNode(`${axis.toUpperCase()} waveform`,`min/max observed envelope · ${units}`,"waveform",canvas=>waveform(canvas,data,view));
    let drag=null;
    wave.canvas.addEventListener("pointerdown",event=>{if(view.id!==activeId||!wave.canvas.plot)return;const p=wave.canvas.plot;drag=Math.max(p.xmin,Math.min(p.xmax,p.value(event.offsetX)));wave.canvas.setPointerCapture(event.pointerId);});
    wave.canvas.addEventListener("pointerup",event=>{if(drag===null||!wave.canvas.plot)return;const p=wave.canvas.plot,end=Math.max(p.xmin,Math.min(p.xmax,p.value(event.offsetX)));
      if(Math.abs(end-drag)>1e-6){$("start").value=Math.min(end,drag).toFixed(6);$("end").value=Math.max(end,drag).toFixed(6);}
      $("marker-time").value=end.toFixed(6);drag=null;waveform(wave.canvas,data,view);});
    wave.canvas.addEventListener("pointercancel",()=>{drag=null;});
    const psd=plotNode("Power spectral density",`${fmt(data.spectrum.bin_spacing_hz)} Hz/bin · ${fmt(data.spectrum.windows,0)} windows`,"psd",canvas=>spectrum(canvas,data));
    psd.panel.querySelector(".plot-note").textContent=`dB re 1 ${data.spectrum.units}. Rejected timing windows: ${fmt(data.spectrum.discarded_windows,0)}.`;
    const spec=plotNode("Spectrogram","valid windows only","spectrogram",canvas=>spectrogram(canvas,data));article.append(wave.panel,psd.panel,spec.panel);
    const details=el("details",null,"card-details");details.append(el("summary","Peaks, transient markers and baseline"),
      table(["Frequency Hz","Peak amplitude","PSD"],data.peaks.slice(0,8).map(p=>[fmt(p.frequency_hz),fmt(p.amplitude_peak),fmt(p.psd)])));
    const signature=el("p",null,"signature");signature.append(el("strong",`Signature hint: ${data.signature.label||"unknown"}`));
    details.append(signature,el("p",(data.signature.reasons||[]).join(" "),"hint"),
      el("p",`Transient candidates: ${data.transients.length}; robust baseline: ${fmt(data.baseline.median_rms)} ${units} RMS.`,"muted"));
    if(data.transients.length)details.append(table(["Start s","End s","Peak RMS"],data.transients.slice(0,20).map(p=>[fmt(p.start_s??p.time_s),fmt(p.end_s),fmt(p.max_rms??p.rms)])));
    article.append(details);
    if(view.derived){const box=el("div",null,"audio-section"),receipt=view.derived.diagnostics,counts=receipt.counts||{};box.append(el("h3",`Derived listening copy · ${fmt(receipt.output_rate_hz,0)} Hz PCM16`));const player=el("audio");player.controls=true;player.preload="none";player.src=artifactURL(view.derived.artifact_id);box.append(player,el("p",`${fmt(counts.invalid_output_silence_samples,0)} unsupported output frames encoded as silence · ${fmt(counts.interpolated_output_samples,0)} interpolation-influenced frames · ${fmt(counts.clipped_output_samples,0)} clipped frames.`),el("p","Playback is optional. This resampled audio is not recovered physical measurement."));article.append(box);}
    return article;
  }
  function syncControls(){
    const view=active();if(!view)return;const axes=Object.keys(view.analysis.axes);if(!axes.includes(currentAxis))currentAxis=axes[0]||"z";
    $("axis").replaceChildren(...axes.map(a=>{const o=el("option",a.toUpperCase());o.value=a;return o;}));$("axis").value=currentAxis;
    const cfg=view.analysis.config||{};for(const[id,key]of[["window-length","nperseg"],["window","window"],["overlap","overlap"],["detrend","detrend"],["units","unit_mode"]])if(cfg[key]!==undefined)$(id).value=String(cfg[key]);
    $("start").value=view.selection.start_s??"";$("end").value=view.selection.end_s??"";$("open-path").value=view.path;
    document.querySelector('label[for="full-scale"]').textContent=`PCM full scale (${view.metadata.units} recorded)`;
  }
  function render(){
    drawFunctions=[];$("empty").hidden=state.sessions.length>0;$("tools-panel").hidden=state.sessions.length===0;
    $("active-session").replaceChildren(...(state.sessions.length?state.sessions:[{id:"",name:"No session open"}]).map(s=>{const o=el("option",s.name);o.value=s.id;return o;}));$("active-session").value=activeId;
    $("sessions").replaceChildren(...state.sessions.map(card));$("workspace-path").textContent=state.workspace||"";
    const view=active();
    if(view){
      $("metadata").textContent=JSON.stringify({source_sha256:view.source_sha256,source:view.analysis.source,timing:view.analysis.timing,configuration:view.analysis.config,
        calibration:view.metadata.calibration||null,cross_axis:view.analysis.cross_axis,limitations:view.analysis.limitations,recording:view.inspection},null,2);
      $("markers").replaceChildren(...view.markers.map((m,i)=>{const row=el("div",null,"marker-row"),remove=el("button","×");remove.setAttribute("aria-label",`Remove marker ${m.label}`);
        remove.addEventListener("click",()=>submit("markers",{session_id:view.id,markers:view.markers.filter((_,j)=>j!==i)}).catch(e=>fail(e.message)));
        row.append(el("span",`${fmt(m.time_s)} s`,"marker-time"),el("span",m.label),remove);return row;}));
      $("event-result").replaceChildren();if(view.event_comparison)$("event-result").append(el("pre",JSON.stringify(view.event_comparison,null,2)));
      $("harmonic-result").replaceChildren();if(view.harmonics)$("harmonic-result").append(table(["Order","Target Hz","Bin Hz","Peak amplitude"],view.harmonics.harmonics.map(h=>[h.order,fmt(h.target_hz),fmt(h.bin_hz),fmt(h.amplitude_peak)])));
    }
    $("comparison-panel").hidden=!state.comparison;$("comparison").replaceChildren();
    if(state.comparison){const c=state.comparison.result;$("comparison").append(el("p",`${c.amplitudes_comparable?"Amplitude comparison admitted":"Amplitude ratios withheld"}: ${c.reason}`,"muted"),
      table(["Axis","Left AC RMS","Right AC RMS","Change dB","Peak shift Hz","Spectral shape"],Object.entries(c.axes).map(([axis,v])=>[axis.toUpperCase(),fmt(v.left_ac_rms),fmt(v.right_ac_rms),fmt(v.ac_rms_change_db),fmt(v.dominant_shift_hz),fmt(v.spectral_cosine)])));}
    $("device-panel").hidden=!state.devices;if(state.devices)$("devices").textContent=JSON.stringify(state.devices,null,2);
    $("downloads-panel").hidden=!state.artifacts.length;
    $("downloads").replaceChildren(...state.artifacts.map(a=>{const row=el("div",null,"download-row"),link=el("a",a.name);link.href=artifactURL(a.id);link.download=a.name;row.append(link,el("span","Saved locally","muted"));return row;}));
    requestAnimationFrame(()=>drawFunctions.forEach(draw=>draw()));
  }
  function renderJob(jobs){
    const job=jobs?.current,busy=job&&["running","cancelling"].includes(job.status),failedAttempt=job?.result?.return_code>0;
    $("cancel").disabled=!busy;actionButtons.forEach(id=>$(id).disabled=!!busy);
    $("job-dot").className="dot"+(busy?" busy":job?.status==="failed"||failedAttempt?" error-dot":"");
    $("job-label").textContent=job?`${job.action.replaceAll("-"," ")} · ${failedAttempt?"failed attempt retained":job.status}`:"Ready for a recording";
    $("job-detail").textContent=job?(busy?job.progress.message:(job.error||job.result?.path||job.result?.capture_directory||"Operation completed; raw source identity retained.")):"Open a session or explicitly create a synthetic fixture.";
    if(job?.result?.capture_directory)$("usb-bundle").value=job.result.capture_directory;
    if(job?.result?.path&&job.action==="capture-ble")$("open-path").value=job.result.path;
    if(job?.error&&job.error!==lastError&&job.status==="failed"){fail(job.error);lastError=job.error;}
    const obs=job?.progress?.observation;$("live-panel").hidden=!obs;
    if(obs){$("live-observation").textContent=JSON.stringify(obs,null,2);const d=obs.device,metrics=$("live-metrics");metrics.replaceChildren();
      if(d)metrics.append(metric("Physical source",fmt(d.source_rate_millihz/1000),"Hz · measured"),metric("USB output",fmt(d.uac_rate,0),"Hz · derived PCM"),
        metric("Source misses",fmt(d.source.missed,0),"lifetime counter"),metric("Source intervals",fmt(d.source.intervals,0),"lifetime denominator"));}
  }
  let polling=false;
  async function poll(){
    if(polling)return;polling=true;
    try{
      const update=await api(`/api/state?since=${revision}`);$("connection").textContent="Local connection";
      if(update.sessions){
        state=update;revision=update.revision;const result=update.jobs.current?.result;
        if(result?.session_id&&update.jobs.current.id!==lastJob){activeId=result.session_id;lastJob=update.jobs.current.id;}
        if(!state.sessions.some(s=>s.id===activeId))activeId=state.sessions.at(-1)?.id||"";
        syncControls();render();
        if(update.analysis_available===false)fail("Analysis needs the optional lab dependencies. Run setup-contactmic-lab.ps1 or install contactmic-host[lab].");
      }renderJob(update.jobs);
    }catch(e){$("connection").textContent="Local server unavailable";fail(e.message);}
    finally{polling=false;clearTimeout(pollTimer);pollTimer=setTimeout(()=>poll(),800);}
  }
  window.addEventListener("resize",()=>requestAnimationFrame(()=>drawFunctions.forEach(draw=>draw())));
  if(!token)fail("Use the complete local URL printed by contactmic-lab; it includes this session's access token.");else poll();
})();
