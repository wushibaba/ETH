(() => {
  const $ = (id) => document.getElementById(id);
  const allowedIntervals = [500, 1000, 2000, 5000, 10000];
  const state = { devices: [], events: [], thresholds: {temperature:35,humidity:85,battery_voltage:24}, selected: localStorage.getItem('fieldlink-selected-device') || 'msp-board', filter: '', paused: false, pollMs: 2000, timer: 0, flight: false, toast: 0, historyTimer: 0 };
  const h = (value) => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const formatTime = (seconds, fallback = '—') => seconds ? new Date(seconds * 1000).toLocaleTimeString('zh-CN', {hour12:false}) : fallback;
  const selectedDevice = () => state.devices.find(d => d.id === state.selected) || state.devices[0] || null;
  const hasAlarm = d => d?.profile === 'zhm22' ? Number(d.zhm22?.active_alarm_count) > 0 : !!(Number(d.smoke)||Number(d.water)||Number(d.door)||Number(d.temperature)>state.thresholds.temperature||Number(d.humidity)>state.thresholds.humidity||Number(d.battery_voltage)<state.thresholds.battery_voltage);

  function toast(message) {
    const node = $('toast'); node.textContent = message; node.classList.add('show');
    clearTimeout(state.toast); state.toast = setTimeout(() => node.classList.remove('show'), 2600);
  }

  async function api(path, options = {}) {
    const response = await fetch(path, { cache: 'no-store', ...options, headers: { ...(options.body ? {'Content-Type':'application/json'} : {}), ...(options.headers || {}) } });
    if (response.headers.get('content-type')?.includes('application/json')) {
      const result = await response.json();
      if (!response.ok || result.ok === false) throw new Error(result.error || `HTTP ${response.status}`);
      return result;
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response;
  }

  function renderFleet() {
    const query = state.filter.trim().toLowerCase();
    const devices = state.devices.filter(d => `${d.name} ${d.host} ${d.id}`.toLowerCase().includes(query));
    $('fleet-grid').innerHTML = devices.length ? devices.map(d => {
      const status = d.status || 'connecting';
      const data = d.data || {};
      const label = status === 'online' ? '在线' : status === 'degraded' ? '降级' : status === 'offline' ? '离线' : status === 'paused' ? '已暂停' : '连接中';
      const source = d.kind === 'real' ? '实板' : '模拟';
      const alarm = d.data && hasAlarm(data);
      return `<article class="fleet-card ${h(status)} ${d.id === state.selected ? 'selected' : ''}" data-device="${h(d.id)}">
        <button class="fleet-select" data-select="${h(d.id)}" aria-label="选中 ${h(d.name)}"><span class="fleet-avatar ${d.kind === 'real' ? 'hardware' : ''}">${d.kind === 'real' ? 'MCU' : 'SIM'}</span><span class="fleet-identity"><strong>${h(d.name)}</strong><small>${source}设备${d.kind === 'real' ? ` · ${h(d.host)}:${d.port}` : ''}</small></span><span class="status-badge ${h(status)}"><i></i>${label}</span></button>
        <div class="fleet-reading"><span><small>${data.zhm22 ? '直流母线' : '温度'}</small><strong>${data.zhm22 ? `${data.zhm22.dc.bus_voltage.value.toFixed(1)}V` : data.temperature == null ? '—' : `${Number(data.temperature).toFixed(1)}°C`}</strong></span><span><small>${data.zhm22 ? '负载率' : '湿度'}</small><strong>${data.zhm22 ? `${data.zhm22.dc.load_rate.value.toFixed(1)}%` : data.humidity == null ? '—' : `${Number(data.humidity).toFixed(1)}%`}</strong></span><span><small>${data.zhm22 ? '总电流' : '电池'}</small><strong>${data.zhm22 ? `${data.zhm22.dc.total_current.value.toFixed(1)}A` : data.battery_voltage == null ? '—' : `${Number(data.battery_voltage).toFixed(1)}V`}</strong></span><span><small>告警</small><strong class="${alarm ? 'danger-text' : ''}">${alarm ? '活动' : '正常'}</strong></span></div>
        <div class="fleet-meta"><span>最近成功 ${formatTime(d.last_ok)}</span><span>${d.latency_ms == null ? 'RTT —' : `RTT ${d.latency_ms} ms`}</span><span>失败 ${d.fail_streak} · 重试 ${d.retries} · 漏采 ${d.missed_polls}</span></div>
        ${d.last_error && status !== 'paused' ? `<div class="fleet-error" title="${h(d.last_error)}">${h(d.last_error)}</div>` : ''}
        <div class="device-collector-controls"><label>采集周期<select data-poll="${h(d.id)}"><option value="0" ${d.poll_ms == null ? 'selected' : ''}>跟随全局</option>${[[500,'0.5 秒'],[1000,'1 秒'],[2000,'2 秒'],[5000,'5 秒'],[10000,'10 秒']].map(([v,t])=>`<option value="${v}" ${d.poll_ms===v?'selected':''}>${t}</option>`).join('')}</select></label><button data-enable="${h(d.id)}" class="device-toggle">${d.enabled?'暂停采集':'恢复采集'}</button>${!['msp-board','ups-sim-01','ac-sim-01','env-sim-01'].includes(d.id)?`<button data-remove="${h(d.id)}" class="device-toggle remove-device">移除</button>`:''}</div>
        ${d.kind === 'simulated' ? `<div class="fault-control"><label for="fault-${h(d.id)}">故障演练</label><select id="fault-${h(d.id)}" data-fault="${h(d.id)}"><option value="none" ${d.fault === 'none' ? 'selected' : ''}>正常</option><option value="offline" ${d.fault === 'offline' ? 'selected' : ''}>离线</option><option value="timeout" ${d.fault === 'timeout' ? 'selected' : ''}>丢弃响应 / 超时</option><option value="delay" ${d.fault === 'delay' ? 'selected' : ''}>响应延迟</option></select></div>` : ''}
      </article>`;
    }).join('') : '<div class="fleet-loading">没有匹配的设备</div>';
    $('fleet-subtitle').textContent = `${state.devices.length} 台设备 · 选中后查看详情和写入`;
    const selected = selectedDevice();
    if (selected) {
      $('selected-device-name').textContent = `${selected.name} · ${selected.kind === 'real' ? '实板' : '模拟'}`;
      $('write-target').textContent = `${selected.name}（${selected.kind === 'real' ? '实板' : '模拟'}）`;
      $('export-device').innerHTML = `<option value="all">全部设备</option>${state.devices.map(d => `<option value="${h(d.id)}" ${d.id === selected.id ? 'selected' : ''}>${h(d.name)}</option>`).join('')}`;
      $('device-ip').value = selected.kind === 'real' ? selected.host : $('device-ip').value;
    }
    document.querySelectorAll('[data-select]').forEach(button => button.addEventListener('click', () => selectDevice(button.dataset.select)));
    document.querySelectorAll('[data-fault]').forEach(select => select.addEventListener('change', () => setFault(select.dataset.fault, select.value)));
    document.querySelectorAll('[data-poll]').forEach(select => select.addEventListener('change', () => setDevicePoll(select.dataset.poll, Number(select.value))));
    document.querySelectorAll('[data-enable]').forEach(button => button.addEventListener('click', () => setDeviceEnabled(button.dataset.enable, button.textContent.trim() === '恢复采集')));
    document.querySelectorAll('[data-remove]').forEach(button => button.addEventListener('click', () => removeDevice(button.dataset.remove)));
  }

  async function selectDevice(id) {
    if (!state.devices.some(d => d.id === id)) return;
    state.selected = id; localStorage.setItem('fieldlink-selected-device', id); renderFleet(); renderSelected(); await loadHistory();
  }

  function renderSelected() {
    const device = selectedDevice();
    if (!device) return;
    const d = device.data;
    const zhm = device.profile === 'zhm22' && d?.zhm22;
    $('zhm22-panel').hidden = device.profile !== 'zhm22';
    $('register-write').hidden = device.profile === 'zhm22';
    document.querySelector('.metrics-grid').hidden = device.profile === 'zhm22';
    document.querySelector('.points-panel').hidden = device.profile === 'zhm22';
    document.querySelector('.trend-wrap').hidden = device.profile === 'zhm22';
    document.querySelector('.trend-legend').hidden = device.profile === 'zhm22';
    if (device.kind === 'real') { $('device-port').value = device.port; $('unit-id').value = device.unit; $('device-profile').value = device.profile; }
    const live = device.status === 'online';
    $('network-state').innerHTML = `<i class="${live ? 'green-dot' : device.status === 'degraded' ? 'amber-dot' : device.status === 'paused' ? 'amber-dot' : 'red-dot'}"></i>${live ? 'Modbus 在线' : device.status === 'degraded' ? '通讯降级' : device.status === 'offline' ? '设备离线' : device.status === 'paused' ? '采集已暂停' : '连接中'}`;
    $('sample-source').textContent = `${device.name} · ${device.kind === 'real' ? '实板' : '模拟'} · ${d ? `更新 ${formatTime(device.last_ok)}` : '等待首个采样'}`;
    $('source-label').textContent = device.kind === 'real' ? `实板 ${device.host}` : `模拟设备 ${device.name}`;
    $('connection-hint').textContent = device.kind === 'real' ? `${device.host}:${device.port} · Unit ${device.unit} · ${live ? '采集在线' : device.last_error || '等待连接'}` : '模拟设备不使用物理网络 · 可在设备卡片注入故障';
    $('demo-badge').innerHTML = `<i></i>${live ? (device.kind === 'real' ? '实板在线' : '模拟在线') : device.status === 'degraded' ? '通讯降级' : device.status === 'offline' ? '设备离线' : '正在连接'}`;
    $('demo-badge').classList.toggle('live-badge', live && device.kind === 'real');
    $('updated-at').textContent = device.last_ok ? (live ? '刚刚' : `最后成功 ${formatTime(device.last_ok)}`) : '等待采样';
    const okCount = state.devices.filter(x => x.status === 'online').length;
    const badCount = state.devices.filter(x => x.status === 'degraded').length;
    const offCount = state.devices.filter(x => x.status === 'offline').length;
    const pausedCount = state.devices.filter(x => x.status === 'paused').length;
    $('online-count').innerHTML = `<i class="green-dot"></i>${okCount} / ${state.devices.length}`;
    $('degraded-count').textContent = badCount;
    $('offline-count').textContent = offCount;
    $('paused-count').textContent = pausedCount;
    const alarmDevices = state.devices.filter(x => x.data && hasAlarm(x.data)).length;
    $('alarm-count').textContent = alarmDevices;
    $('system-state').textContent = offCount ? `${offCount} 台设备离线` : badCount ? `${badCount} 台设备通讯降级` : alarmDevices ? '存在活动告警' : '设备群组运行正常';
    $('system-hint').textContent = `${okCount} 在线 · ${badCount} 降级 · ${offCount} 离线 · ${pausedCount} 暂停 · 实板和模拟设备分开显示`;
    $('clock').textContent = new Date().toLocaleTimeString('zh-CN', {hour12:false});
    if (!d) {
      if (device.profile === 'zhm22') renderZhm22(null, device);
      $('temperature').textContent = '—'; $('humidity').textContent = '—'; $('mains-voltage').textContent = '—'; $('mains-frequency').textContent = '—'; $('battery-voltage').textContent = '—'; $('battery-percent').textContent = '—'; $('battery-level').style.width = '0%';
      $('points-body').innerHTML = `<tr><td colspan="5"><div class="empty-events">暂无有效采样 · ${h(device.last_error || '等待采集')}</div></td></tr>`;
      return;
    }
    if (zhm) { renderZhm22(zhm, device); return; }
    $('temperature').textContent = Number(d.temperature).toFixed(1);
    $('humidity').textContent = Number(d.humidity).toFixed(1);
    $('mains-voltage').textContent = Number(d.mains_voltage).toFixed(1);
    $('mains-frequency').textContent = `${(Number(d.mains_frequency) / 10).toFixed(1)} Hz`;
    $('battery-voltage').textContent = Number(d.battery_voltage).toFixed(1);
    $('battery-percent').textContent = `${Number(d.battery_percent)}%`;
    $('battery-level').style.width = `${Math.max(0, Math.min(100, Number(d.battery_percent)))}%`;
    const pointValues = [
      ['t','♨','环境温度',`${Number(d.temperature).toFixed(1)} °C`,Number(d.temperature)>state.thresholds.temperature],
      ['h','◌','环境湿度',`${Number(d.humidity).toFixed(1)} %RH`,Number(d.humidity)>state.thresholds.humidity],
      ['smoke','⌁','烟雾传感器',Number(d.smoke)?'告警':'正常',!!Number(d.smoke)],
      ['water','≈','漏水检测',Number(d.water)?'水浸':'无水浸',!!Number(d.water)],
      ['door','⌑','机房门磁',Number(d.door)?'已打开':'已关闭',!!Number(d.door)],
      ['power','ϟ','市电输入',`${Number(d.mains_voltage).toFixed(1)} V`,Number(d.mains_voltage)<200],
      ['battery','▰','后备电池',`${Number(d.battery_voltage).toFixed(1)} V · ${Number(d.battery_percent)}%`,Number(d.battery_voltage)<state.thresholds.battery_voltage],
    ];
    $('points-body').innerHTML = pointValues.map(([kind,icon,name,value,alarm], index) => `<tr><td><span class="point-name"><i class="point-symbol ${kind}">${icon}</i>${name}</span></td><td><span class="point-value">${h(value)}</span></td><td><span class="state-pill ${alarm?'alarm-pill':''}">${alarm?'告警':'正常'}</span></td><td><span class="address">${index<5?`3${String(index+1).padStart(4,'0')}`:`3${String(index+1).padStart(4,'0')}`}</span></td><td><span class="time-cell">${formatTime(device.last_ok)}</span></td></tr>`).join('');
    $('points-live-label').textContent = live ? '采集中' : `数据陈旧 · 上次成功 ${formatTime(device.last_ok)}`;
  }

  function renderZhm22(data, device) {
    const label = (obj) => obj?.label ?? (obj?.value == null ? '—' : `${obj.value}${obj.unit ? ` ${obj.unit}` : ''}`);
    $('zhm22-sample-state').textContent = data ? `${device.kind === 'real' ? '实板' : '模拟'} · 更新 ${formatTime(device.last_ok)}` : (device.last_error || '等待首个采样');
    if (!data) { $('zhm22-summary').innerHTML = '<div class="zhm-empty">暂无 ZHM22 数据</div>'; $('zhm22-modules').innerHTML = ''; $('zhm22-alarms').innerHTML = ''; $('zhm22-branches').innerHTML = ''; $('zhm22-settings').innerHTML = ''; return; }
    const dc = data.dc || {};
    const summaryKeys = ['source','bus_voltage','load_rate','input_a_voltage','input_b_voltage','rated_power','branch_count','total_current','total_power','total_energy'];
    $('zhm22-summary').innerHTML = summaryKeys.map(key => `<div class="zhm-stat"><small>${h(dc[key]?.name || key)}</small><strong>${h(label(dc[key]))}</strong></div>`).join('');
    const f = (module, key) => module.fields.find(x => x.key === key)?.value;
    $('zhm22-modules').innerHTML = (data.modules || []).map(m => `<tr><td>模块 ${m.number}</td><td>${Number(f(m,'output_voltage')).toFixed(1)}</td><td>${Number(f(m,'output_current')).toFixed(1)}</td><td>${Number(f(m,'input_a_voltage')).toFixed(1)} / ${Number(f(m,'input_b_voltage')).toFixed(1)}</td><td>${Number(f(m,'input_a_temperature')).toFixed(1)} / ${Number(f(m,'input_b_temperature')).toFixed(1)} / ${Number(f(m,'output_temperature')).toFixed(1)}</td><td>${m.status.fault?'故障':m.status.communication_fault?'通讯故障':m.status.on?'运行':'停机'}</td></tr>`).join('');
    $('zhm22-branches').innerHTML = (data.branches || []).map(b => `<tr><td>支路 ${b.number}</td>${b.fields.map(field=>`<td>${h(label(field))}</td>`).join('')}</tr>`).join('');
    const alarmItems = Object.values(data.alarms || {}).flatMap(a => (a.active_bits || []).map(bit => `${a.name} · ${bit.name}`));
    $('zhm22-alarms').innerHTML = alarmItems.length ? alarmItems.map(item=>`<span class="alarm-chip">${h(item)}</span>`).join('') : '<span class="alarm-clear">当前无活动故障位</span>';
    $('zhm22-settings').innerHTML = (data.settings || []).map(setting => `<div class="setting-row"><div><strong>${h(setting.name)}</strong><small>0x${setting.address.toString(16).toUpperCase()} · ${setting.enum ? Object.entries(setting.enum).map(([v,n])=>`${v}=${n}`).join(' / ') : `允许 ${setting.min}–${setting.max} ${setting.raw_unit || ''}`}</small></div><label>${setting.enum ? `<select data-setting-value="${setting.address}">${Object.entries(setting.enum).map(([v,n])=>`<option value="${v}" ${Number(v)===setting.raw?'selected':''}>${h(v)} · ${h(n)}</option>`).join('')}</select>` : `<input type="number" min="${setting.min}" max="${setting.max}" value="${setting.raw}" data-setting-value="${setting.address}">`}</label><button class="write-btn compact" data-setting-write="${setting.address}">FC06 写入</button><span class="setting-result" id="setting-result-${setting.address}">当前 ${h(label(setting))}</span></div>`).join('');
    document.querySelectorAll('[data-setting-write]').forEach(button => button.addEventListener('click', async () => {
      const address = Number(button.dataset.settingWrite), input = document.querySelector(`[data-setting-value="${address}"]`), value = Number(input.value);
      const setting = data.settings.find(x => x.address === address);
      if (!Number.isInteger(value) || value < setting.min || value > setting.max) return toast(`${setting.name}超出范围`);
      if (!window.confirm(`确认向 ${device.name} 写入「${setting.name}」=${value}？写入后将立即回读确认。`)) return;
      button.disabled = true; const resultNode = $(`setting-result-${address}`); resultNode.textContent = '写入与回读中…';
      try { const result = await api(`/api/device/${encodeURIComponent(device.id)}/write`, {method:'POST',body:JSON.stringify({address,value})}); resultNode.textContent = result.telemetry_refreshed ? 'FC06 已回读确认 · 遥测已刷新' : 'FC06 已确认 · 等待遥测刷新'; resultNode.className='setting-result success-text'; await refreshFleet(); }
      catch (error) { resultNode.textContent = `写入失败 · ${error.message}`; resultNode.className='setting-result error-text'; }
      finally { button.disabled = false; }
    }));
  }

  function renderEvents() {
    const events = state.events;
    const selected = selectedDevice();
    const filtered = selected ? events.filter(e => e.device_id === selected.id) : events;
    const pending = filtered.filter(e => e.active && !e.acknowledged).length;
    const active = filtered.filter(e => e.active).length;
    $('event-count').textContent = `${filtered.length} 条`;
    $('pending-events').textContent = pending;
    $('active-events').innerHTML = `${active} <small>活动</small>`;
    $('alert-list').innerHTML = filtered.length ? filtered.slice(0, 12).map(e => `<div class="alert-item ${e.severity==='info'?'info':''} ${e.severity==='critical'?'critical':''}"><i class="alert-mark"></i><div class="alert-copy"><strong>${h(e.title)}</strong><small>${h(e.detail)} · ${h(state.devices.find(d=>d.id===e.device_id)?.name || e.device_id)}</small></div><span class="alert-time">${formatTime(e.ts)}</span></div>`).join('') : '<div class="empty-events">当前设备暂无事件</div>';
    $('ack-btn').disabled = pending === 0;
    $('ack-btn').classList.toggle('disabled', pending === 0);
  }

  async function loadHistory() {
    const device = selectedDevice();
    if (!device) return;
    try {
      const result = await api(`/api/device/${encodeURIComponent(device.id)}/history?from=${Date.now()/1000-3600}&to=${Date.now()/1000}`);
      drawTrend(result.samples || []);
    } catch { $('trend-meta').textContent = '历史数据暂不可用'; }
  }

  function drawTrend(samples) {
    const canvas = $('trend-chart'); if (!canvas) return;
    const rect = canvas.getBoundingClientRect(); const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.floor(rect.width * ratio)); canvas.height = Math.max(1, Math.floor(rect.height * ratio));
    const ctx = canvas.getContext('2d'); ctx.scale(ratio, ratio);
    const w = rect.width, hgt = rect.height, pad = {l:28,r:6,t:8,b:16};
    ctx.clearRect(0,0,w,hgt); ctx.strokeStyle = 'rgba(157,177,193,.13)'; ctx.lineWidth=1;
    for(let i=0;i<4;i++){const y=pad.t+(hgt-pad.t-pad.b)*i/3;ctx.beginPath();ctx.moveTo(pad.l,y);ctx.lineTo(w-pad.r,y);ctx.stroke();}
    if(samples.length < 2){ $('trend-meta').textContent = `${samples.length} 个历史点 · 采样保存间隔约 5 秒`; return; }
    const line=(key,color,min,max)=>{ctx.strokeStyle=color;ctx.lineWidth=2;ctx.beginPath();samples.forEach((s,i)=>{const x=pad.l+(w-pad.l-pad.r)*i/(samples.length-1);const y=pad.t+(hgt-pad.t-pad.b)*(1-(Number(s[key])-min)/(max-min));if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y);});ctx.stroke();};
    line('temperature','#69d8c1',10,40); line('humidity','#8da8ff',20,100);
    $('trend-meta').textContent = `${samples.length} 个点 · ${formatTime(samples[0].ts)} 至 ${formatTime(samples.at(-1).ts)}`;
  }

  async function refreshFleet(manual = false) {
    if (state.flight) return;
    state.flight = true;
    try {
      const result = await api('/api/fleet');
      state.devices = result.devices || []; state.events = result.events || []; state.thresholds = result.thresholds || state.thresholds;
      if (!state.devices.some(d => d.id === state.selected)) state.selected = state.devices[0]?.id || '';
      renderFleet(); renderSelected(); renderEvents();
      if (result.poll_ms !== state.pollMs) setPolling(result.poll_ms, false);
      if (manual) toast('设备状态已刷新');
    } catch (error) {
      $('system-state').textContent = '网页桥接服务未连接'; $('system-hint').textContent = '请在后台启动 tools/web_bridge.py';
      $('fleet-grid').innerHTML = `<div class="fleet-loading error-text">读取设备状态失败：${h(error.message)}</div>`;
      if (manual) toast(`读取失败：${error.message}`);
    } finally { state.flight = false; }
  }

  function schedulePolling() {
    clearInterval(state.timer); state.timer = 0;
    if (!state.paused) state.timer = setInterval(() => refreshFleet(), state.pollMs);
  }

  function setPolling(interval, persist = true) {
    state.pollMs = allowedIntervals.includes(Number(interval)) ? Number(interval) : 2000;
    $('poll-interval').value = String(state.pollMs); $('cycle-label').textContent = `${state.pollMs/1000} 秒`;
    if (persist) localStorage.setItem('fieldlink-poll-interval', String(state.pollMs));
    schedulePolling();
  }

  async function setFault(deviceId, fault) {
    try { await api(`/api/device/${encodeURIComponent(deviceId)}/fault`, {method:'POST',body:JSON.stringify({fault,delay:2})}); toast(fault === 'none' ? '故障注入已关闭' : `已为 ${state.devices.find(d=>d.id===deviceId)?.name || '设备'} 注入 ${fault==='offline'?'离线':fault==='timeout'?'超时':'延迟'} 场景`); await refreshFleet(); }
    catch(error) { toast(`故障设置失败：${error.message}`); await refreshFleet(); }
  }

  async function setDevicePoll(deviceId, interval) {
    try { await api(`/api/device/${encodeURIComponent(deviceId)}/polling`, {method:'POST',body:JSON.stringify({interval_ms:interval||null})}); toast('该设备采集周期已更新'); await refreshFleet(); }
    catch(error) { toast(`周期设置失败：${error.message}`); await refreshFleet(); }
  }

  async function setDeviceEnabled(deviceId, enabled) {
    try { await api(`/api/device/${encodeURIComponent(deviceId)}/enabled`, {method:'POST',body:JSON.stringify({enabled})}); toast(enabled?'设备采集已恢复':'设备采集已暂停'); await refreshFleet(); }
    catch(error) { toast(`设备设置失败：${error.message}`); await refreshFleet(); }
  }

  async function removeDevice(deviceId) {
    const device=state.devices.find(d=>d.id===deviceId); if(!device)return;
    if(!window.confirm(`从当前设备列表移除「${device.name}」？历史样本和事件会保留在本机数据库中。`))return;
    try { await api(`/api/device/${encodeURIComponent(deviceId)}/delete`,{method:'POST',body:'{}'}); if(state.selected===deviceId){state.selected='msp-board';localStorage.setItem('fieldlink-selected-device',state.selected);} toast(`已移除 ${device.name}`); await refreshFleet(); }
    catch(error) { toast(`移除失败：${error.message}`); }
  }

  async function writeRegisters(multiple) {
    const device = selectedDevice(); if (!device) return toast('请先选择设备');
    const address = Number($(multiple ? 'multi-address' : 'write-address').value);
    const raw = multiple ? $('multi-values').value.split(',').map(v=>v.trim()) : [$('write-value').value];
    if (!Number.isInteger(address) || address < 0 || address > 5 || raw.some(v=>!/^\d+$/.test(v))) return toast('地址需为 0–5，值需为逗号分隔的整数');
    const values=raw.map(Number);
    if (!values.length || address+values.length>6 || values.some(v=>!Number.isInteger(v)||v<0||v>65535)) return toast('写入范围须在地址 0–5，值须为 0–65535');
    const button=$(multiple?'multi-write-btn':'write-btn'), resultNode=$(multiple?'multi-write-result':'write-result');
    button.disabled=true; resultNode.textContent=`正在写入 ${device.name}…`; resultNode.classList.remove('error-text','success-text');
    try {
      const result=await api(`/api/device/${encodeURIComponent(device.id)}/${multiple?'write_multiple':'write'}`,{method:'POST',body:JSON.stringify(multiple?{address,values}:{address,value:values[0]})});
      resultNode.textContent=`FC${multiple?16:6} 已确认回读 · ${device.name} · 地址 ${address}${values.length>1?`–${address+values.length-1}`:''} = ${values.join(', ')}`;resultNode.classList.add('success-text');
      toast(result.telemetry_refreshed===false?'寄存器已确认，遥测刷新待完成':'写入及回读确认成功'); await new Promise(r=>setTimeout(r,100)); await refreshFleet();
    } catch(error) { resultNode.textContent=`写入未确认 · ${error.message}`;resultNode.classList.add('error-text');toast(`写入未确认：${error.message}`); }
    finally { button.disabled=false; }
  }

  function download(kind) {
    const device=$('export-device').value; const seconds=Number($('export-range').value); const to=Date.now()/1000; const from=to-seconds;
    const params=new URLSearchParams({kind,from:String(from),to:String(to)}); if(device!=='all')params.set('device',device);
    const link=document.createElement('a'); link.href=`/api/export.csv?${params}`; link.download=`fieldlink_${kind}.csv`; document.body.appendChild(link); link.click(); link.remove();
    toast(`正在导出${kind==='events'?'事件':'遥测'} CSV`);
  }

  $('refresh-btn').addEventListener('click',()=>{refreshFleet(true);$('refresh-btn').classList.remove('spinning');requestAnimationFrame(()=>$('refresh-btn').classList.add('spinning'));});
  $('pause-btn').addEventListener('click',event=>{state.paused=!state.paused;event.currentTarget.innerHTML=state.paused?'<span>▶</span>恢复刷新':'<span>Ⅱ</span>暂停刷新';schedulePolling();if(!state.paused)refreshFleet();toast(state.paused?'已暂停浏览器状态刷新（后台采集继续）':'已恢复状态刷新');});
  $('poll-interval').addEventListener('change',async event=>{const interval=Number(event.target.value);setPolling(interval);try{await api('/api/polling',{method:'POST',body:JSON.stringify({interval_ms:interval})});toast(`采集周期已设为 ${interval/1000} 秒`);}catch(error){toast(`周期设置失败：${error.message}`);}});
  $('device-filter').addEventListener('input',event=>{state.filter=event.target.value;renderFleet();});
  $('connect-btn').addEventListener('click',async()=>{try{await api('/api/connect',{method:'POST',body:JSON.stringify({host:$('device-ip').value,port:Number($('device-port').value),unit:Number($('unit-id').value),profile:$('device-profile').value})});toast('实板连接参数已更新');await refreshFleet();}catch(error){toast(`设备配置失败：${error.message}`);}});
  $('write-btn').addEventListener('click',()=>writeRegisters(false)); $('multi-write-btn').addEventListener('click',()=>writeRegisters(true));
  $('ack-btn').addEventListener('click',async()=>{const device=selectedDevice();if(!device)return;try{const result=await api(`/api/device/${encodeURIComponent(device.id)}/ack`,{method:'POST',body:'{}'});toast(`已确认 ${result.acknowledged} 条事件`);await refreshFleet();}catch(error){toast(`确认失败：${error.message}`);}});
  $('add-sim-btn').addEventListener('click',()=>{$('new-device-kind').value='simulated';$('new-real-fields').hidden=true;$('new-device-name').value=`SIM-${String(state.devices.filter(d=>d.kind==='simulated').length+1).padStart(2,'0')}`;$('device-dialog').showModal();});
  $('add-device-btn').addEventListener('click',()=>{$('new-device-kind').value='real';$('new-real-fields').hidden=false;$('new-device-name').value='Modbus TCP 设备';$('device-dialog').showModal();});
  $('new-device-kind').addEventListener('change',event=>{$('new-real-fields').hidden=event.target.value!=='real';});
  $('device-cancel').addEventListener('click',()=>$('device-dialog').close());
  $('device-form').addEventListener('submit',async event=>{event.preventDefault();const kind=$('new-device-kind').value;const body={kind,name:$('new-device-name').value,host:$('new-device-host').value,port:Number($('new-device-port').value),unit:Number($('new-device-unit').value),profile:$('new-device-profile').value};try{const result=await api('/api/devices',{method:'POST',body:JSON.stringify(body)});$('device-dialog').close();state.selected=result.device.id;localStorage.setItem('fieldlink-selected-device',state.selected);toast(`已添加 ${result.device.name}`);await refreshFleet();}catch(error){toast(`添加设备失败：${error.message}`);}});
  $('export-telemetry').addEventListener('click',()=>download('telemetry')); $('export-events').addEventListener('click',()=>download('events'));
  $('threshold-settings-btn').addEventListener('click',()=>{$('threshold-temperature').value=state.thresholds.temperature;$('threshold-humidity').value=state.thresholds.humidity;$('threshold-battery').value=state.thresholds.battery_voltage;$('threshold-dialog').showModal();});
  $('threshold-cancel').addEventListener('click',()=>$('threshold-dialog').close());
  $('threshold-form').addEventListener('submit',async event=>{event.preventDefault();const thresholds={temperature:Number($('threshold-temperature').value),humidity:Number($('threshold-humidity').value),battery_voltage:Number($('threshold-battery').value)};try{const result=await api('/api/thresholds',{method:'POST',body:JSON.stringify(thresholds)});state.thresholds=result.thresholds;localStorage.setItem('fieldlink-thresholds',JSON.stringify(result.thresholds));$('threshold-dialog').close();toast('告警阈值已保存');await refreshFleet();}catch(error){toast(`阈值保存失败：${error.message}`);}});
  $('view-all-btn').addEventListener('click',()=>toast('已显示全部可用遥测点位'));
  const saved=Number(localStorage.getItem('fieldlink-poll-interval')); if(allowedIntervals.includes(saved))state.pollMs=saved;
  setPolling(state.pollMs,false); renderEvents(); refreshFleet().then(async()=>{const saved=localStorage.getItem('fieldlink-thresholds');if(saved){try{const thresholds=JSON.parse(saved);if(['temperature','humidity','battery_voltage'].every(key=>Number.isFinite(Number(thresholds[key])))){const result=await api('/api/thresholds',{method:'POST',body:JSON.stringify(thresholds)});state.thresholds=result.thresholds;}}catch{} }}); state.historyTimer=setInterval(loadHistory,15000); window.addEventListener('resize',loadHistory);
})();
