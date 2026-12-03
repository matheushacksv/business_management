(function(){
'use strict';
var S=null,PID=0,CAN=false;
var app=document.getElementById('app');
var cur=0,EM=false,dirty=false,hist=[],sel={},kst={},saveT=null,saving=false,saveState='';
var TN={stats:'Números em destaque',text:'Texto',list:'Lista',cards:'Cartões',gallery:'Fotos e vídeos',pricing:'Preços',ptable:'Tabela de preços',perda:'Calculadora de perda',sim:'Simulador de meta',kit:'Kit de Rampa'};

/* ---------- utilitários ---------- */
function T(){return S.tabs[cur];}
function uid(){return Math.random().toString(36).slice(2,8);}
function esc(s){return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
function clean(h){
  var t=document.createElement('template'); t.innerHTML=String(h==null?'':h);
  function w(n){
    var o='';
    for(var c=n.firstChild;c;c=c.nextSibling){
      if(c.nodeType===3){o+=esc(c.nodeValue);}
      else if(c.nodeType===1){
        var tg=c.tagName;
        if(tg==='B'||tg==='STRONG'){o+='<b>'+w(c)+'</b>';}
        else if(tg==='I'||tg==='EM'){o+='<i>'+w(c)+'</i>';}
        else if(tg==='BR'){o+='<br>';}
        else if(tg==='DIV'||tg==='P'){o+=w(c)+'<br>';}
        else{o+=w(c);}
      }
    }
    return o;
  }
  return w(t.content).replace(/(<br>)+$/,'');
}
function strip(h){var t=document.createElement('template');t.innerHTML=String(h||'');return (t.content.textContent||'').trim();}
function f0(n){n=+n||0;return n.toLocaleString('pt-BR',{style:'currency',currency:'BRL',minimumFractionDigits:Number.isInteger(n)?0:2,maximumFractionDigits:2});}
function f2(n){n=+n||0;return n.toLocaleString('pt-BR',{style:'currency',currency:'BRL'});}
function nf(n){return n.toLocaleString('pt-BR');}
function rt(p){return p.indexOf('S:')===0?[S,p.slice(2)]:[T(),p];}
function get(p){var r=rt(p);return r[1].split('.').reduce(function(o,k){return o==null?o:o[k];},r[0]);}
function set(p,v){var r=rt(p),ks=r[1].split('.'),last=ks.pop();var o=ks.reduce(function(o,k){return o[k];},r[0]);o[last]=v;}
function fill(o,d){Object.keys(d).forEach(function(k){var v=d[k];if(o[k]===undefined){o[k]=JSON.parse(JSON.stringify(v));}else if(v&&typeof v==='object'&&!Array.isArray(v)){fill(o[k],v);}});}
function ytId(u){
  var m=String(u||'').match(/(?:youtu\.be\/|youtube\.com\/(?:watch\?(?:.*&)?v=|shorts\/|embed\/|live\/))([A-Za-z0-9_-]{11})/);
  return m?m[1]:'';
}
function thumbOf(it){
  if(it.cover&&S.pool[it.cover])return S.pool[it.cover];
  var y=ytId(it.href);
  return y?'https://i.ytimg.com/vi/'+y+'/hqdefault.jpg':'';
}

/* ---------- padrões dos blocos ---------- */
function defSim(){return {type:'sim',title:'Simulador de meta',sub:'Quantos leads você precisa para bater a sua meta? Troque os números de exemplo pelos do seu comercial. A conta volta do faturamento até o lead.',
  t:{meta:'Meta de faturamento por mês (R$)',ticket:'Ticket médio (R$)',fech:'Fechamento (%)',fechH:'Reuniões realizadas que viram venda',comp:'Comparecimento (%)',compH:'Reuniões agendadas que acontecem',agd:'Agendamento (%)',agdH:'Leads no perfil que marcam reunião',qual:'Leads no perfil (%)',qualH:'Leads que são o seu cliente ideal',cpl:'Custo por lead (R$, opcional)',mel:'E se o fechamento melhorar com o processo novo?',melL:'sem mudança',leadsL:'leads por mês para chegar à meta',f1:'Leads',f2:'Leads no perfil',f3:'Reuniões agendadas',f4:'Reuniões realizadas',f5:'Vendas'},
  vals:{meta:100000,ticket:10000,fech:20,comp:70,agd:40,qual:35,cpl:40}};}
function defPerda(){return {type:'perda',title:'Quanto você deixa na mesa todo mês?',sub:'Preencha com os números do seu comercial.',
  t:{params:'Parâmetros do negócio',result:'Resultado',ticket:'Ticket médio do contrato',atual:'Contratos fechados hoje por mês',sol:'Contratos que fecharia com a solução',unit:'contratos',
    c1:'Perda mensal por inação',c1n:'por mês na mesa',c2:'Perda acumulada em 12 meses',c2n:'custo real de não agir',c3:'Ganho potencial anual com solução',c3n:'contratos/mês × 12 meses',
    b1:'Receita atual / mês',b2:'Receita c/ solução / mês',b3:'Vendas perdidas / mês',b3u:'contratos/mês'},
  vals:{ticket:15000,atual:5,sol:8}};}
function defKit(){return {type:'kit',title:'Kit de Rampa do vendedor novo',sub:'Para o vendedor novo chegar mais rápido ao primeiro resultado.',
  yesT:'O que é',yes:['Um material pronto, entregue uma vez, para o seu gestor aplicar com cada vendedor novo','Um plano de 30 dias, semana a semana, e um scorecard para o gestor medir a evolução','Role-plays e scripts do seu nicho para o vendedor treinar antes de falar com cliente'],
  noT:'O que não é',no:['Um treinamento que criamos para cada contratação nova','Um acompanhamento nosso para cada vendedor que entrar','Uma promessa de prazo fixo: o objetivo é encurtar o tempo, e o ritmo depende do vendedor'],
  weeks:[{t:'Semana 1',d:'Produto, cliente ideal e scripts.'},{t:'Semana 2',d:'Prospecção e qualificação, com o gestor ao lado.'},{t:'Semana 3',d:'Reuniões e objeções, com role-play.'},{t:'Semana 4',d:'Autonomia e checagem final.'}],
  scT:'Scorecard do vendedor',rule:'Marque o que você viu o vendedor fazer, não o que ele estudou.',head:'O vendedor consegue...',cols:['Ainda não faz','Faz com ajuda','Faz sozinho'],
  rows:['Explicar o produto e dizer quem é o cliente ideal','Fazer a abordagem usando o script','Qualificar o lead com as perguntas certas','Conduzir a reunião do começo ao fim','Responder objeções e pedir o fechamento','Registrar tudo no CRM'],
  how:['<b>Ainda não faz:</b> o vendedor travou ou ainda não tentou.','<b>Faz com ajuda:</b> ele faz, mas você precisou corrigir, lembrar o script ou estar do lado.','<b>Faz sozinho:</b> ele fez do começo ao fim, sem você precisar intervir.'],
  uso:'Preencha toda sexta-feira, olhando só para o que você viu o vendedor fazer na semana. As linhas que não estiverem em “Faz sozinho” viram o foco de treino da semana seguinte.',
  progT:'Linhas em “Faz sozinho”',done:'Pronto para atender sozinho.',demo:'Exemplo: clique nas bolinhas para simular o preenchimento.'};}
function mk(t){
  switch(t){
    case 'item':return 'Novo item';
    case 'card':return {title:'Novo cartão',sub:'',items:['Primeiro item']};
    case 'gbox':return {style:'box',title:'Novo bloco',items:['Primeiro item']};
    case 'gchips':return {style:'chips',title:'Novas etiquetas',items:['Etiqueta']};
    case 'opt':return {id:uid(),label:'Nova opção',note:'à vista',pix:0,p12:0};
    case 'addon':return {id:uid(),label:'Novo adicional',pix:0,p12:0};
    case 'panel':return {title:'Novo painel',items:['Primeiro item'],ids:[]};
    case 'row':return {name:'Nova opção',pix:0,p12:0};
    case 'week':return {t:'Semana',d:'Descreva a semana.'};
    case 'step':return {name:'Plano',price:'R$ 0',current:false};
    case 'para':return 'Novo parágrafo.';
    case 'btn':return {t:'Novo botão',to:T().sections[0]?T().sections[0].id:''};
    case 'krow':return 'Nova competência';
    case 'stat':return {n:'100%',t:'Descreva o resultado',w:''};
  }
  return '';
}
function mkSec(type){
  var id='s'+uid();
  switch(type){
    case 'stats':return {id:id,type:'stats',title:'',items:[mk('stat'),mk('stat'),mk('stat')]};
    case 'text':return {id:id,type:'text',title:'Novo tópico',sub:'',paras:['Escreva aqui o texto do tópico.']};
    case 'list':return {id:id,type:'list',title:'Novo tópico',sub:'',items:['Primeiro item'],groups:[]};
    case 'cards':return {id:id,type:'cards',title:'Novo tópico',sub:'',cards:[mk('card')]};
    case 'gallery':return {id:id,type:'gallery',title:'Fotos e vídeos de cases',sub:'',items:[],note:''};
    case 'pricing':return {id:id,type:'pricing',title:'Investimento',sub:'',opts:[mk('opt')],panels:[],bonus:''};
    case 'ptable':return {id:id,type:'ptable',title:'Investimento',sub:'',head:['Opção','À vista','Cartão de crédito'],rows:[mk('row')]};
  }
  return {id:id,type:type};
}
function normTab(tb){
  tb.hero=tb.hero||{};tb.hero.btns=tb.hero.btns||[];tb.footer=tb.footer||{};
  tb.sections.forEach(function(s){
    if(!s.id)s.id='s'+uid();
    if(s.type==='sim')fill(s,defSim());
    if(s.type==='kit')fill(s,defKit());
    if(s.type==='perda')fill(s,defPerda());
    if(s.type==='pricing'){
      s.addons=s.addons||[];
      var ids=s.opts.map(function(o){return o.id;}).concat(s.addons.map(function(o){return o.id;}));
      s.panels.forEach(function(p){p.ids=(p.ids||[]).filter(function(x){return ids.indexOf(x)>-1;});});
    }
  });
}
function normalize(){S.pool=S.pool||{};S.meta=S.meta||{title:'O Henriquecedor 2026'};S.tabs.forEach(normTab);}

/* ---------- peças de HTML ---------- */
function ed(p,tag,cls,ph){
  var a=EM?' contenteditable="true" spellcheck="true" data-ph="'+esc(ph||'Escreva aqui')+'"':'';
  return '<'+tag+' class="'+(cls?cls+' ':'')+(EM?'ed':'')+'" data-p="'+p+'"'+a+'>'+clean(get(p))+'</'+tag+'>';
}
function cb(act,arr,i,lbl,ttl,cls){return '<button type="button" class="cb '+(cls||'')+'" data-act="'+act+'" data-arr="'+arr+'" data-i="'+i+'" title="'+ttl+'" aria-label="'+ttl+'">'+lbl+'</button>';}
function ctl(arr,i,n){
  if(!EM)return '';
  return '<span class="ctl">'+(i>0?cb('up',arr,i,'↑','Subir'):'')+(i<n-1?cb('down',arr,i,'↓','Descer'):'')+cb('del',arr,i,'×','Excluir','del')+'</span>';
}
function addb(arr,tpl,lbl){return EM?'<button type="button" class="addb" data-act="add" data-arr="'+arr+'" data-tpl="'+tpl+'">+ '+lbl+'</button>':'';}
function lst(tag,arr,cls){
  var a=get(arr),h='<'+tag+' class="'+cls+'">';
  a.forEach(function(t,i){h+='<li>'+ed(arr+'.'+i,'span','','Escreva o item')+ctl(arr,i,a.length)+'</li>';});
  return h+'</'+tag+'>'+addb(arr,'item','Adicionar item');
}
function secBar(s,si){return '<div class="secbar"><span class="k">Tópico: '+TN[s.type]+'</span>'+ctl('sections',si,T().sections.length)+'</div>';}

/* ---------- hero e rodapé ---------- */
function rStairs(side){
  var it=side.items,n=it.length,h='<div><div class="stairs2" role="img" aria-label="Escada de planos">';
  it.forEach(function(s,i){
    var ht=n<2?300:Math.round(90+i*(210/(n-1)));
    h+='<div class="stp'+(s.current?' cur':'')+'" style="height:'+ht+'px;--i:'+i+'">'+(s.current?'<span class="here">você está aqui</span>':'')+
      ed('hero.side.items.'+i+'.name','span','nm','Nome')+((s.price||EM)?ed('hero.side.items.'+i+'.price','span','pr','Texto opcional'):'')+
      (EM?'<span class="ctl2">'+cb('cur','',i,'★','Marcar como plano atual')+ctl('hero.side.items',i,n)+'</span>':'')+'</div>';
  });
  h+='</div>';
  if(EM)h+=addb('hero.side.items','step','Adicionar degrau')+'<button type="button" class="addb" data-act="rmside">Remover bloco lateral</button>';
  return h+'</div>';
}
function rPanel(side){
  return '<div class="panel-in">'+ed('hero.side.title','h4','','Título')+lst('ul','hero.side.items','checks')+(EM?'<button type="button" class="addb" data-act="rmside">Remover bloco lateral</button>':'')+'</div>';
}
function rHero(){
  var H=T().hero,h='<header class="hero"><div class="wrap">'+ed('hero.brand','p','brand','Marca')+'<div class="hero-grid"><div>';
  h+='<h1>'+ed('hero.h1a','span','','Título')+ed('hero.h1b','span','g','Destaque do título')+'</h1>';
  h+=ed('hero.lede','p','lede','Texto de apresentação');
  h+='<div class="cta">';
  H.btns.forEach(function(b,i){
    var cls='btn'+(i>0?' ghost':'');
    if(EM){
      h+='<span class="btnw"><span class="'+cls+' ed" contenteditable="true" data-p="hero.btns.'+i+'.t" data-ph="Botão">'+clean(b.t)+'</span><select data-t="hero.btns.'+i+'.to" aria-label="Para onde o botão leva">'+
        T().sections.map(function(s){return '<option value="'+esc(s.id)+'"'+(s.id===b.to?' selected':'')+'>'+esc(strip(s.title)||'Tópico')+'</option>';}).join('')+'</select>'+ctl('hero.btns',i,H.btns.length)+'</span>';
    }else{
      h+='<a class="'+cls+'" href="#" data-go="'+esc(b.to)+'">'+clean(b.t)+'</a>';
    }
  });
  h+=addb('hero.btns','btn','Adicionar botão')+'</div></div>';
  if(H.side&&H.side.type==='stairs')h+=rStairs(H.side);
  else if(H.side&&H.side.type==='panel')h+=rPanel(H.side);
  else if(EM)h+='<div><button type="button" class="addb" data-act="sidestairs">+ Adicionar degraus de planos</button> <button type="button" class="addb" data-act="sidepanel">+ Adicionar caixa de itens</button></div>';
  return h+'</div></div></header>';
}
function rFooter(){var F=T().footer;return '<footer><div class="wrap">'+ed('footer.brand','p','fb','Marca')+(F.text||EM?ed('footer.text','p','','Observação do rodapé'):'')+'</div></footer>';}

/* ---------- tópicos ---------- */
function rList(sec,P){
  var h=lst('ul',P+'.items',EM?'checks':'tiles');
  sec.groups.forEach(function(g,gi){
    var GP=P+'.groups.'+gi;
    h+='<div class="'+(g.style==='chips'?'cursos':'apost')+'">'+(EM?'<div class="ctlrow">'+ctl(P+'.groups',gi,sec.groups.length)+'</div>':'')+ed(GP+'.title','h4','','Título do bloco')+lst('ul',GP+'.items',g.style==='chips'?'chips':'checks')+'</div>';
  });
  if(EM)h+=addb(P+'.groups','gbox','Adicionar bloco em caixa')+' '+addb(P+'.groups','gchips','Adicionar bloco de etiquetas');
  return h;
}
function rCards(sec,P){
  var h='<div class="cards">';
  sec.cards.forEach(function(c,ci){
    var CP=P+'.cards.'+ci;
    h+='<div class="card">'+(EM?'<div class="ctlrow">'+ctl(P+'.cards',ci,sec.cards.length)+'</div>':'')+ed(CP+'.title','h4','','Título');
    if(c.sub||EM)h+=ed(CP+'.sub','span','t','Subtítulo');
    if(!EM&&c.items.length===1)h+='<p>'+clean(c.items[0])+'</p>';
    else h+=lst('ol',CP+'.items','');
    h+='</div>';
  });
  h+='</div>';
  return h+addb(P+'.cards','card','Adicionar cartão');
}
function gItem(sec,P,si,i){
  var it=sec.items[i],IP=P+'.items.'+i,h='';
  var ar=+it.ar>0?+it.ar:(it.k==='img'?1.6:16/9);
  h+='<div class="'+(it.k==='img'?'mi':'vi')+'" style="--ar:'+ar.toFixed(4)+'">';
  if(it.k==='img'){
    var im='<img src="'+esc(S.pool[it.ref]||it.src||'')+'" alt="'+esc(it.alt||it.cap||'Imagem')+'" loading="lazy">';
    h+=EM?'<div class="shotw">'+im+'</div>':'<button type="button" class="shot" aria-label="Ampliar imagem">'+im+'</button>';
  }else if(it.k==='vid'){
    var pst=(it.cover&&S.pool[it.cover])?S.pool[it.cover]:'';
    h+='<div class="vid" data-ref="'+esc(it.ref)+'"><video playsinline preload="none"'+(pst?' poster="'+esc(pst)+'"':'')+'></video><button type="button" class="vplay" aria-label="Reproduzir vídeo">▶</button></div>'+(pst?'<div class="vpw"'+(it.url?' data-url="'+esc(it.url)+'"':'')+'><img class="vposter" src="'+esc(pst)+'" alt=""><span class="vbadge">▶</span><span class="vlab">'+(it.url?'Toque para assistir ao vídeo':'Vídeo')+'</span></div>':'');
    if(EM)h+='<label class="hint">Link externo do vídeo (usado no PDF)<input type="url" class="tin" data-t="'+IP+'.url" value="'+esc(it.url||'')+'" placeholder="https://..." style="width:100%;margin-top:4px"></label>';
    if(EM)h+='<label class="addb">+ Capa<input type="file" accept="image/*" hidden data-cover="'+i+'" data-si="'+si+'"></label>';
  }else{
    var th=thumbOf(it);
    var inner=(th?'<img class="vthumb" src="'+esc(th)+'" alt="">':'')+'<span class="play" aria-hidden="true">▶</span><span class="vt">'+(EM?esc(it.href):'Assistir o vídeo')+'</span>';
    h+=EM?'<div class="vcard">'+inner+'</div>':'<a class="vcard" data-url="'+esc(it.href)+'" href="'+esc(it.href)+'" target="_blank" rel="noopener noreferrer">'+inner+'</a>';
    if(EM)h+='<label class="addb">+ Capa<input type="file" accept="image/*" hidden data-cover="'+i+'" data-si="'+si+'"></label>';
  }
  if(EM)h+='<div class="ctlrow">'+ctl(P+'.items',i,sec.items.length)+'</div>';
  if(it.cap||EM)h+=ed(IP+'.cap','p','cap','Legenda (opcional)');
  return h+'</div>';
}
function rGallery(sec,P,si){
  var imgs=[],vids=[];
  sec.items.forEach(function(it,i){(it.k==='img'?imgs:vids).push(i);});
  var h='';
  if(imgs.length)h+='<div class="gallery">'+imgs.map(function(i){return gItem(sec,P,si,i);}).join('')+'</div>';
  if(vids.length)h+='<div class="vwall">'+vids.map(function(i){return gItem(sec,P,si,i);}).join('')+'</div>';
  if(EM){
    h+='<div class="upl"><label class="addb">+ Foto<input type="file" accept="image/*" multiple hidden data-up="img" data-si="'+si+'"></label> '+
      '<label class="addb">+ Vídeo (arquivo, até 30 MB)<input type="file" accept="video/*" hidden data-up="vid" data-si="'+si+'"></label> '+
      '<span class="vl"><input type="url" class="tin" placeholder="https://link-do-video" data-vl="'+si+'" aria-label="Link do vídeo"><button type="button" class="addb" data-act="vlink" data-si="'+si+'">+ Vídeo (link)</button></span></div>'+
      '<p class="hint">Vídeo em arquivo fica dentro do HTML, então prefira vídeos comprimidos. Links do YouTube mostram a capa sozinhos; para outros links, use “+ Capa”.</p>';
  }
  if(sec.note||EM)h+=ed(P+'.note','p','note','Observação (opcional)');
  return h;
}
function priceBlock(o){
  return '<div class="price"><span class="lbl">'+clean(o.note)+'</span><strong class="v-pix">'+f0(o.pix)+'</strong>'+(o.p12?'<span class="v-12">ou 12x de '+f2(o.p12)+' no cartão de crédito</span>':'')+'</div>';
}
function curOpt(sec){var k=sel[T().id+'/'+sec.id];var f=function(id){return sec.opts.filter(function(o){return o.id===id;})[0];};return f(k)||f(sec.def)||sec.opts[0];}
var sel2={};
function addSel(sec){var k=T().id+'/'+sec.id;return sel2[k]||(sel2[k]=[]);}
function selAddons(sec){var a=addSel(sec);return (sec.addons||[]).filter(function(x){return a.indexOf(x.id)>-1;});}
function totalOf(sec){
  var b=curOpt(sec)||{note:'',pix:0,p12:0},ad=selAddons(sec);
  return {note:b.note,pix:(+b.pix||0)+ad.reduce(function(t,x){return t+(+x.pix||0);},0),p12:b.p12?(+b.p12)+ad.reduce(function(t,x){return t+(+x.p12||0);},0):0};
}
function rPricing(sec,P){
  var opts=sec.opts,adds=sec.addons||[],cur2=curOpt(sec),on=selAddons(sec),onIds=on.map(function(x){return x.id;});
  var right=opts.length>1||adds.length>0;
  var h='<div class="pcard"><div class="pgrid'+(right?'':' one')+'"><div class="pleft">';
  if(cur2)h+=priceBlock(totalOf(sec));
  if(on.length)h+='<p class="padd">Inclui: '+esc(on.map(function(x){return strip(x.label);}).join(' + '))+'</p>';
  h+='<div class="pprices">'+opts.map(function(o){return '<div class="pp"><b>'+clean(o.label)+'</b><span>'+f0(o.pix)+' '+clean(o.note)+'</span>'+(o.p12?'<span>ou 12x de '+f2(o.p12)+' no cartão de crédito</span>':'')+'</div>';}).join('')+'</div>';
  if(sec.bonus||EM)h+='<p class="bonus">'+ed(P+'.bonus','span','','Observação sobre o preço (opcional)')+'</p>';
  h+='</div>';
  if(right){
    h+='<div class="pright">';
    if(opts.length>1)h+='<div class="optlist" role="group" aria-label="Configuração">'+opts.map(function(o){return '<button type="button" class="optrow" data-act="sel" data-sid="'+esc(sec.id)+'" data-oid="'+esc(o.id)+'" aria-pressed="'+(o===cur2?'true':'false')+'"><span>'+clean(o.label)+'</span><b>'+f0(o.pix)+'</b></button>';}).join('')+'</div>';
    if(adds.length){
      h+='<div class="adds" role="group" aria-label="Adicionais opcionais"><small>Adicionais opcionais</small>'+adds.map(function(x){var o2=onIds.indexOf(x.id)>-1;return '<button type="button" class="addrow" data-act="addon" data-sid="'+esc(sec.id)+'" data-aid="'+esc(x.id)+'" aria-pressed="'+(o2?'true':'false')+'"><span><i aria-hidden="true">'+(o2?'✓':'+')+'</i>'+clean(x.label)+'</span>'+(o2?'<b>+ '+f0(x.pix)+'</b>':'')+'</button>';}).join('')+'</div>';
    }
    h+='</div>';
  }
  h+='</div>';
  if(sec.panels.length){
    var isOn=function(p){return p.ids.some(function(x){return (cur2&&x===cur2.id)||onIds.indexOf(x)>-1;});};
    var anyOn=sec.panels.some(isOn);
    h+='<div class="pans'+((anyOn||EM)?'':' empty')+'">';
    sec.panels.forEach(function(p,pi){
      var pon=isOn(p);
      var PP=P+'.panels.'+pi;
      var names=opts.concat(adds).filter(function(o){return p.ids.indexOf(o.id)>-1;}).map(function(o){return strip(o.label);}).join(', ');
      h+='<div class="addon'+((EM||pon)?'':' off')+'">'+(EM?'<div class="ctlrow">'+ctl(P+'.panels',pi,sec.panels.length)+'</div>':'')+ed(PP+'.title','h4','','Título do painel')+lst('ul',PP+'.items','')+
        (names?'<p class="onlyprint">Incluso em: '+esc(names)+'</p>':'');
      if(EM){
        h+='<div class="chks"><small>Aparece com:</small>'+opts.concat(adds).map(function(o){return '<label class="chk"><input type="checkbox" data-c="panelopt" data-arr="'+PP+'.ids" data-oid="'+esc(o.id)+'"'+(p.ids.indexOf(o.id)>-1?' checked':'')+'> '+esc(strip(o.label))+'</label>';}).join('')+'</div>';
      }
      h+='</div>';
    });
    h+='</div>';
  }
  if(EM)h+=addb(P+'.panels','panel','Adicionar painel');
  if(EM){
    h+='<div class="oed"><h4>Opções e valores</h4><p class="note">Opção que abre selecionada: <select data-t="'+P+'.def" aria-label="Opção inicial">'+opts.map(function(o){return '<option value="'+esc(o.id)+'"'+(o.id===(sec.def||opts[0].id)?' selected':'')+'>'+esc(strip(o.label))+'</option>';}).join('')+'</select></p>';
    opts.forEach(function(o,i){
      var OP=P+'.opts.'+i;
      h+='<div class="orow">'+ed(OP+'.label','span','','Nome da opção')+ed(OP+'.note','span','','Texto sobre o preço')+
        '<span><small>À vista</small><input class="nin" type="number" step="0.01" data-n="'+OP+'.pix" data-r="1" value="'+esc(o.pix)+'" aria-label="Valor à vista"></span>'+
        '<span><small>Parcela 12x</small><input class="nin" type="number" step="0.01" data-n="'+OP+'.p12" data-r="1" value="'+esc(o.p12)+'" aria-label="Valor da parcela em 12x"></span>'+ctl(P+'.opts',i,opts.length)+'</div>';
    });
    h+=addb(P+'.opts','opt','Adicionar opção');
    h+='<h4 style="margin-top:20px">Adicionais opcionais</h4><p class="note">Somam ao valor da opção escolhida. Começam desmarcados para o cliente.</p>';
    adds.forEach(function(x,i){
      var AP=P+'.addons.'+i;
      h+='<div class="orow">'+ed(AP+'.label','span','','Nome do adicional')+'<span></span>'+
        '<span><small>À vista (+)</small><input class="nin" type="number" step="0.01" data-n="'+AP+'.pix" data-r="1" value="'+esc(x.pix)+'" aria-label="Valor à vista do adicional"></span>'+
        '<span><small>Parcela 12x (+)</small><input class="nin" type="number" step="0.01" data-n="'+AP+'.p12" data-r="1" value="'+esc(x.p12)+'" aria-label="Valor somado à parcela em 12x"></span>'+ctl(P+'.addons',i,adds.length)+'</div>';
    });
    h+=addb(P+'.addons','addon','Adicionar adicional')+'</div>';
  }
  return h+'</div>';
}
function rPtable(sec,P){
  var h='<div class="tt"><div class="tr hd">'+[0,1,2].map(function(j){return ed(P+'.head.'+j,'span','','Coluna');}).join('')+'</div>';
  sec.rows.forEach(function(r,i){
    var RP=P+'.rows.'+i;
    if(EM){
      h+='<div class="tr"><span>'+ed(RP+'.name','span','nm','Descrição')+ctl(P+'.rows',i,sec.rows.length)+'</span>'+
        '<span><input class="nin" type="number" step="0.01" data-n="'+RP+'.pix" data-r="1" value="'+esc(r.pix)+'" aria-label="Valor à vista"></span>'+
        '<span><input class="nin" type="number" step="0.01" data-n="'+RP+'.p12" data-r="1" value="'+esc(r.p12)+'" aria-label="Parcela em 12x"></span></div>';
    }else{
      h+='<div class="tr">'+ed(RP+'.name','span','nm','Descrição')+'<span class="pix">'+f2(r.pix)+'</span><span class="p12">12x de '+f2(r.p12)+'</span></div>';
    }
  });
  return h+'</div>'+addb(P+'.rows','row','Adicionar linha');
}
function rStats(sec,P){
  var h='<div class="stats" style="--n:'+Math.max(1,sec.items.length)+'">';
  sec.items.forEach(function(it,i){h+='<div class="stat2"><b class="n">'+ed(P+'.items.'+i+'.n','span','','Número')+'</b>'+ed(P+'.items.'+i+'.t','span','tx','Descrição')+((it.w||EM)?ed(P+'.items.'+i+'.w','span','who','Nome do cliente'):'')+ctl(P+'.items',i,sec.items.length)+'</div>';});
  return h+'</div>'+addb(P+'.items','stat','Adicionar número');
}
function rText(sec,P){
  var h='';
  sec.paras.forEach(function(t,i){h+='<div class="paraw">'+ed(P+'.paras.'+i,'p','para','Escreva o parágrafo')+ctl(P+'.paras',i,sec.paras.length)+'</div>';});
  return h+addb(P+'.paras','para','Adicionar parágrafo');
}
function fldHtml(sec,P,key,hint,wide){
  return '<div class="f'+(wide?' wide':'')+'"><div class="lab">'+ed(P+'.t.'+key,'span','','Rótulo')+'</div><input type="number" inputmode="decimal" data-f="'+key+'" value="'+esc(sec.vals[key])+'"'+(EM?' data-n="'+P+'.vals.'+key+'"':'')+' aria-label="'+esc(strip(sec.t[key]))+'">'+
    (hint?'<small>'+ed(P+'.t.'+hint,'span','','Dica')+'</small>':'')+'</div>';
}
function rSim(sec,P){
  var fld=function(k,h,w){return fldHtml(sec,P,k,h,w);};
  var h='<div class="sim"><div><div class="fields">'+fld('meta','',false)+fld('ticket','',false)+fld('fech','fechH',false)+fld('comp','compH',false)+fld('agd','agdH',false)+fld('qual','qualH',false)+fld('cpl','',true)+
    '<div class="f wide"><div class="lab">'+ed(P+'.t.mel','span','','Rótulo')+'</div><input type="range" min="0" max="20" step="1" value="0" data-f="mel" aria-label="Melhoria no fechamento em pontos"><div class="rng"><span>'+ed(P+'.t.melL','span','','Rótulo')+'</span><b data-o="mel">+0 pontos</b></div></div></div></div>'+
    '<div aria-live="polite"><div class="big" data-o="leads">0</div><p class="bigl">'+ed(P+'.t.leadsL','span','','Rótulo')+'</p><div>';
  [1,2,3,4,5].forEach(function(n){h+='<div class="fr'+(n===5?' last':'')+'"><span>'+ed(P+'.t.f'+n,'span','','Etapa')+'</span><div><div class="b" data-o="b'+n+'"></div></div><b data-o="v'+n+'"></b></div>';});
  return h+'</div><p class="sum" data-o="sum"></p><p class="delta" data-o="delta"></p></div></div>';
}
function rPerda(sec,P){
  function fin(key,pre,suf){
    return '<div class="f"><div class="lab">'+ed(P+'.t.'+key,'span','','Rótulo')+'</div><div class="fin">'+(pre?'<span class="pre">'+pre+'</span>':'')+
      '<input type="number" inputmode="decimal" data-f="'+key+'" value="'+esc(sec.vals[key])+'"'+(EM?' data-n="'+P+'.vals.'+key+'"':'')+' aria-label="'+esc(strip(sec.t[key]))+'">'+
      (suf?'<span class="suf">'+suf+'</span>':'')+'</div></div>';
  }
  var unit=ed(P+'.t.unit','span','','Unidade');
  var h='<div class="pbox"><div class="loss2"><div><p class="eyebrow">'+ed(P+'.t.params','span','','Título')+'</p><div class="fields1">'+
    fin('ticket','R$','')+fin('atual','',unit)+fin('sol','',unit)+'</div></div>'+
    '<div aria-live="polite"><p class="eyebrow">'+ed(P+'.t.result','span','','Título')+'</p>'+
    '<div class="lcard red"><p class="k">'+ed(P+'.t.c1','span','','Rótulo')+'</p><b data-o="c1" class="r">R$ 0</b><small>'+ed(P+'.t.c1n','span','','Texto')+'</small></div>'+
    '<div class="lcard red"><p class="k">'+ed(P+'.t.c2','span','','Rótulo')+'</p><b data-o="c2" class="r">R$ 0</b><small>'+ed(P+'.t.c2n','span','','Texto')+'</small></div>'+
    '<div class="lcard green"><p class="k">'+ed(P+'.t.c3','span','','Rótulo')+'</p><b data-o="c3" class="g">R$ 0</b><small><span data-o="c3p"></span> '+ed(P+'.t.c3n','span','','Texto')+'</small></div>'+
    '</div></div>'+
    '<div class="lossrow"><div class="lbox"><span>'+ed(P+'.t.b1','span','','Rótulo')+'</span><b data-o="b1">R$ 0</b></div>'+
    '<div class="lbox"><span>'+ed(P+'.t.b2','span','','Rótulo')+'</span><b data-o="b2" class="g">R$ 0</b></div>'+
    '<div class="lbox"><span>'+ed(P+'.t.b3','span','','Rótulo')+'</span><b class="r"><span data-o="b3">0</span> '+ed(P+'.t.b3u','span','','Unidade')+'</b></div></div></div>';
  return h;
}
function rKit(sec,P){
  var h='<div class="yn"><div class="yes">'+ed(P+'.yesT','h4','','Título')+lst('ul',P+'.yes','checks')+'</div><div class="no">'+ed(P+'.noT','h4','','Título')+lst('ul',P+'.no','')+'</div></div>';
  h+='<ol class="weeks">';
  sec.weeks.forEach(function(w,i){h+='<li><b>'+ed(P+'.weeks.'+i+'.t','span','','Semana')+'</b>'+ed(P+'.weeks.'+i+'.d','span','','Descrição')+ctl(P+'.weeks',i,sec.weeks.length)+'</li>';});
  h+='</ol>'+addb(P+'.weeks','week','Adicionar semana');
  h+=ed(P+'.scT','h4','','Título do scorecard')+ed(P+'.rule','p','rule','Regra de preenchimento');
  var st=kst[T().id+'/'+sec.id]||{};
  h+='<div class="score"><div class="sc h">'+ed(P+'.head','span','','Cabeçalho')+[0,1,2].map(function(j){return ed(P+'.cols.'+j,'span','c','Nível');}).join('')+'</div>';
  sec.rows.forEach(function(r,i){
    h+='<div class="sc"><span>'+ed(P+'.rows.'+i,'span','','Competência')+ctl(P+'.rows',i,sec.rows.length)+'</span>';
    [0,1,2].forEach(function(j){h+='<span class="c"><button type="button" class="cell" data-kit="'+esc(T().id+'/'+sec.id)+'" data-i="'+i+'" data-j="'+j+'" aria-pressed="'+(st[i]===j?'true':'false')+'" aria-label="'+esc(strip(r))+': '+esc(strip(sec.cols[j]))+'"></button></span>';});
    h+='</div>';
  });
  h+='</div>'+addb(P+'.rows','krow','Adicionar competência');
  h+='<p class="prog" data-o="prog"></p><p class="demo">'+ed(P+'.demo','span','','Observação')+'</p>';
  h+='<div class="how">'+lst('ul',P+'.how','')+'</div>'+ed(P+'.uso','p','uso','Como usar');
  return h;
}
function rSection(sec,si){
  var P='sections.'+si;
  var cls=sec.type==='stats'?' class="statsec"':sec.type==='sim'?' class="simsec"':(sec.type==='perda'?' class="perdasec"':(sec.type==='kit'?' class="kitsec"':''));
  var h='<section id="'+esc(sec.id)+'" data-si="'+si+'"'+cls+'><div class="wrap">';
  if(EM)h+=secBar(sec,si);
  if(sec.type!=='stats'||sec.title||EM)h+=ed(P+'.title','h2','sec','Título do tópico');
  if((sec.sub||EM)&&sec.type!=='stats')h+=ed(P+'.sub','p','sub','Subtítulo (opcional)');
  switch(sec.type){
    case 'stats':h+=rStats(sec,P);break;
    case 'list':h+=rList(sec,P);break;
    case 'cards':h+=rCards(sec,P);break;
    case 'gallery':h+=rGallery(sec,P,si);break;
    case 'pricing':h+=rPricing(sec,P);break;
    case 'ptable':h+=rPtable(sec,P);break;
    case 'text':h+=rText(sec,P);break;
    case 'sim':h+=rSim(sec,P);break;
    case 'perda':h+=rPerda(sec,P);break;
    case 'kit':h+=rKit(sec,P);break;
  }
  return h+'</div></section>';
}
function addSecUI(){
  return '<section><div class="wrap"><div class="addsec"><h4>Adicionar tópico</h4>'+Object.keys(TN).map(function(k){return '<button type="button" class="addb" data-act="addsec" data-type="'+k+'">+ '+TN[k]+'</button>';}).join(' ')+
    '<h4 style="margin-top:22px">Esta proposta</h4><p class="note">Nome da aba: <input class="tin" data-t="S:tabs.'+cur+'.name" value="'+esc(T().name)+'" aria-label="Nome da aba"> '+
    '<button type="button" class="addb" data-act="dup">Duplicar esta proposta</button> <button type="button" class="addb" data-act="deltab">Excluir esta proposta</button></p>'+
    '<p class="note">Título base do documento: <input class="tin" data-t="S:meta.title" value="'+esc(S.meta.title)+'" aria-label="Título do documento"></p></div></div></section>';
}

/* ---------- calculadoras e scorecard ---------- */
function ce(x){return Math.ceil(Number(x.toFixed(6)));}
function calcSim(sec){
  var si=+sec.getAttribute('data-si');
  function g(k){return sec.querySelector('[data-f="'+k+'"]');}
  function o(k){return sec.querySelector('[data-o="'+k+'"]');}
  function v(k,def,min,max){var x=parseFloat(String(g(k).value).replace(',','.'));if(!isFinite(x)||x<min)x=def;if(x>max)x=max;return x;}
  var meta=v('meta',100000,1,1e9),ticket=v('ticket',10000,1,1e9),fech=v('fech',20,1,100)/100,comp=v('comp',70,1,100)/100,agd=v('agd',40,1,100)/100,qual=v('qual',35,1,100)/100,cpl=v('cpl',0,0,1e6),dp=Number(g('mel').value);
  function chain(f){var vv=ce(meta/ticket),r=ce(vv/f),a=ce(r/comp),m=ce(a/agd),l=ce(m/qual);return {v:vv,r:r,a:a,m:m,l:l};}
  var c=chain(fech);
  o('mel').textContent='+'+dp+' pontos';
  o('leads').textContent=nf(c.l);
  [c.l,c.m,c.a,c.r,c.v].forEach(function(x,i){o('b'+(i+1)).style.width=Math.max(2,x/c.l*100)+'%';o('v'+(i+1)).textContent=nf(x);});
  var sum='Para faturar <strong>'+f0(meta)+'</strong> por mês com ticket de '+f0(ticket)+', você precisa de <strong>'+nf(c.v)+' vendas</strong>.';
  if(cpl>0)sum+=' Com custo por lead de '+f0(cpl)+', o investimento estimado em leads é de <strong>'+f0(c.l*cpl)+'</strong> por mês.';
  o('sum').innerHTML=sum;
  var d=o('delta');
  if(dp>0){
    var f2v=Math.min(1,fech+dp/100),c2=chain(f2v),diff=c.l-c2.l;
    var t='Subindo o fechamento de '+Math.round(fech*100)+'% para '+Math.round(f2v*100)+'%, você precisaria de <strong>'+nf(c2.l)+' leads</strong> por mês';
    if(diff>0){t+=': '+nf(diff)+' a menos';if(cpl>0)t+=', cerca de '+f0(diff*cpl)+' a menos em mídia por mês';}
    d.innerHTML=t+'.';
  }else{d.textContent='Mova o controle para ver quanto uma melhora no fechamento reduz o volume de leads.';}
}
function calcPerda(sec){
  function g(k){return sec.querySelector('[data-f="'+k+'"]');}
  function o(k){return sec.querySelector('[data-o="'+k+'"]');}
  function v(k){var x=parseFloat(String(g(k).value).replace(',','.'));return isFinite(x)&&x>0?x:0;}
  var tk=v('ticket'),at=v('atual'),so=v('sol');
  var dif=Math.max(0,so-at),mes=dif*tk;
  o('c1').textContent=f0(Math.round(mes));
  o('c2').textContent=f0(Math.round(mes*12));
  o('c3').textContent=f0(Math.round(mes*12));
  o('c3p').textContent='+'+(Math.round(dif*10)/10).toLocaleString('pt-BR');
  o('b1').textContent=f0(Math.round(at*tk));
  o('b2').textContent=f0(Math.round(Math.max(so,at)*tk));
  o('b3').textContent=(Math.round(dif*10)/10).toLocaleString('pt-BR');
}
function kitProg(sec){
  var si=+sec.getAttribute('data-si'),K=T().sections[si],st=kst[T().id+'/'+K.id]||{},n=0;
  K.rows.forEach(function(r,i){if(st[i]===2)n++;});
  sec.querySelector('[data-o="prog"]').innerHTML=clean(K.progT)+': <b>'+n+' de '+K.rows.length+'</b>'+(n===K.rows.length&&n>0?'. '+clean(K.done):'.');
}
function runCount(el){
  var orig=el.innerHTML,parts=orig.split(/(\d+)/),nums=[];
  parts.forEach(function(p,i){if(i%2===1)nums.push({i:i,v:parseInt(p,10)});});
  if(!nums.length)return;
  var t0=null,D=1100;
  function step(ts){
    if(t0===null)t0=ts;
    var k=Math.min(1,(ts-t0)/D),e=1-Math.pow(1-k,3),out=parts.slice();
    nums.forEach(function(n){out[n.i]=String(Math.round(n.v*e));});
    el.innerHTML=out.join('');
    if(k<1)requestAnimationFrame(step);else el.innerHTML=orig;
  }
  requestAnimationFrame(step);
}
function animate(){
  if(EM||typeof IntersectionObserver==='undefined')return;
  if(window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches)return;
  var io=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){e.target.classList.add('in');io.unobserve(e.target);}});},{threshold:.08,rootMargin:'0px 0px -6% 0px'});
  Array.prototype.forEach.call(app.querySelectorAll('h2.sec,.sub,.card,.tiles li,.stat2,.lcard,.lbox,.vi,.gallery .mi,.pcard,.apost,.cursos,.pbox,.tt,.yn>div,.weeks li,.score'),function(el,i){el.classList.add('rv');if(el.matches('.tiles li,.gallery .mi,.yn>div'))el.classList.add(el.parentNode&&Array.prototype.indexOf.call(el.parentNode.children,el)%2===0?'l':'r');io.observe(el);});
  var co=new IntersectionObserver(function(es){es.forEach(function(e){if(e.isIntersecting){co.unobserve(e.target);runCount(e.target);}});},{threshold:.5});
  Array.prototype.forEach.call(app.querySelectorAll('.stat2 .n span'),function(n){co.observe(n);});
}
function initDyn(){
  Array.prototype.forEach.call(app.querySelectorAll('.simsec'),calcSim);
  Array.prototype.forEach.call(app.querySelectorAll('.perdasec'),calcPerda);
  Array.prototype.forEach.call(app.querySelectorAll('.kitsec'),kitProg);
  animate();
}

/* ---------- ciclo principal ---------- */
function drawTabs(){
  var n=document.getElementById('tabs');
  n.hidden=S.tabs.length<2;
  n.innerHTML='<div class="sprog"><i id="sprogi"></i></div><div class="tabin">'+S.tabs.map(function(t,i){return '<button type="button" class="tab" data-act="tab" data-i="'+i+'" aria-current="'+(i===cur?'page':'false')+'">'+esc(strip(t.name)||'Proposta')+'</button>';}).join('')+'</div>';
  updProg();
}
function updProg(){var i=document.getElementById('sprogi');if(!i)return;var h=document.documentElement.scrollHeight-window.innerHeight;i.style.width=(h>0?Math.min(100,window.scrollY/h*100):0)+'%';}
function setTitle(){document.title=(strip(T().name)||'Proposta')+' · '+strip(S.meta.title);}
function render(){
  normalize();
  if(cur>=S.tabs.length)cur=S.tabs.length-1;
  document.body.classList.toggle('em',EM);
  var h=rHero()+'<main>';
  T().sections.forEach(function(s,i){h+=rSection(s,i);});
  h+='</main>'+(EM?addSecUI():'')+rFooter();
  app.innerHTML=h;
  drawTabs();setTitle();
  initDyn();
  drawBar();
}
function setStatus(m){var s=document.getElementById('st');if(s)s.textContent=m||'';}
function updSave(){var b=document.getElementById('sv');if(b)b.textContent={saving:'Salvando…',saved:'Salvo',error:'Erro ao salvar'}[saveState]||'';}
function touch(){dirty=true;saveState='saving';updSave();clearTimeout(saveT);saveT=setTimeout(saveNow,1500);}
async function saveNow(){
  clearTimeout(saveT);
  if(saving){saveT=setTimeout(saveNow,500);return;}
  saving=true;dirty=false;
  try{
    var r=await api('/api/proposals/'+PID,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({state:S})});
    if(!r.ok)throw new Error(r.status);
    saveState=dirty?'saving':'saved';
  }catch(e){dirty=true;saveState='error';}
  saving=false;updSave();
}
/* fetch with the session cookie; on 401 refreshes once and retries; still 401 -> login */
async function api(path,init){
  init=Object.assign({credentials:'same-origin'},init);
  var r=await fetch(path,init);
  if(r.status!==401)return r;
  var rf=await fetch('/api/auth/refresh',{method:'POST',credentials:'same-origin'});
  if(rf.ok)r=await fetch(path,init);
  if(r.status===401)location.href='/login';
  return r;
}
async function upload(blob){
  var f=new FormData();f.append('file',blob,'media');
  var r=await api('/api/proposals/media',{method:'POST',body:f});
  if(!r.ok){var b=await r.json().catch(function(){return {};});throw new Error(Array.isArray(b.detail)?b.detail[0]:(b.detail||'envio falhou'));}
  return (await r.json()).url;
}
function dataBlob(d){return fetch(d).then(function(r){return r.blob();});}
function snap(){var j=JSON.stringify(S.tabs);if(hist[hist.length-1]!==j){hist.push(j);if(hist.length>25)hist.shift();}}
function undo(){
  var curj=JSON.stringify(S.tabs);
  while(hist.length){var p=hist.pop();if(p!==curj){S.tabs=JSON.parse(p);touch();render();return;}}
  setStatus('Nada para desfazer.');
}
function drawBar(){
  var b=document.getElementById('bar');
  var h='<div class="in">'+(CAN?'<button type="button" class="bb pri" data-act="mode">'+(EM?'Visualizar como cliente':'Editar proposta')+'</button>':'');
  if(EM){
    h+='<button type="button" class="bb" data-act="fmt" data-cmd="bold" title="Negrito" aria-label="Negrito"><b>B</b></button><button type="button" class="bb" data-act="fmt" data-cmd="italic" title="Itálico" aria-label="Itálico"><i>I</i></button><button type="button" class="bb" data-act="undo">Desfazer</button>';
  }
  h+='<button type="button" class="bb" data-act="pdf">Salvar como PDF</button><span class="st" id="sv" role="status"></span>';
  h+='<span class="st" id="st" role="status"></span></div>';
  b.innerHTML=h;updSave();
}
async function savePdf(){
  var H2C=window.html2canvas,JS=window.jspdf&&window.jspdf.jsPDF;
  if(!H2C||!JS){setStatus('A biblioteca de PDF não carregou. Abrindo a impressão do navegador.');window.print();return;}
  if(EM){EM=false;render();}
  var root=document.documentElement,W=1280,name='Proposta - '+(strip(T().name)||'O Henriquecedor')+'.pdf';
  setStatus('Gerando o PDF... leva alguns segundos.');
  root.classList.add('pdfmode');window.scrollTo(0,0);
  try{
    if(document.fonts&&document.fonts.ready)await document.fonts.ready;
    await new Promise(function(r){setTimeout(r,300);});
    var SEL='#app header.hero, #app main>section, #app footer';
    var els=app.querySelectorAll(SEL),n=els.length,tops=[],hs=[],links=[],measured=false;
    var parts=[];
    for(var i=0;i<n;i++){
      var cv=await H2C(els[i],{scale:1.5,backgroundColor:'#000000',useCORS:true,logging:false,windowWidth:W,scrollX:0,scrollY:0,
        onclone:function(d){
          if(measured)return;measured=true;
          var cl=d.querySelectorAll(SEL),y0=d.querySelector('#app').getBoundingClientRect().top;
          Array.prototype.forEach.call(cl,function(c,k){var r=c.getBoundingClientRect();tops[k]=r.top-y0;hs[k]=r.height;});
          Array.prototype.forEach.call(d.querySelectorAll('[data-url]'),function(c){var r=c.getBoundingClientRect();if(r.width>0&&r.height>0)links.push({u:c.getAttribute('data-url'),x:r.left,y:r.top-y0,w:r.width,h:r.height});});
        }});
      parts.push(cv);
      setStatus('Gerando o PDF... '+Math.round((i+1)/n*100)+'%');
    }
    var MAXH=18000,pages=[],pg=null;
    for(var k=0;k<n;k++){
      if(!pg||(tops[k]+hs[k]-pg.top)>MAXH){pg={top:tops[k],h:0,items:[]};pages.push(pg);}
      pg.items.push(k);pg.h=tops[k]+hs[k]-pg.top;
    }
    var doc=new JS({unit:'px',format:[W,Math.ceil(pages[0].h)],orientation:'p',compress:true,hotfixes:['px_scaling']});
    pages.forEach(function(p,pi){
      if(pi>0)doc.addPage([W,Math.ceil(p.h)],'p');
      doc.setFillColor(0,0,0);doc.rect(0,0,W,Math.ceil(p.h),'F');
      p.items.forEach(function(k){doc.addImage(parts[k].toDataURL('image/jpeg',0.9),'JPEG',0,tops[k]-p.top,W,hs[k],undefined,'FAST');});
      links.forEach(function(l){if(l.y>=p.top&&l.y<p.top+p.h)doc.link(l.x,l.y-p.top,l.w,l.h,{url:l.u});});
    });
    doc.save(name);
    setStatus('PDF baixado: '+name);
  }catch(e){
    setStatus('Não consegui gerar o PDF direto ('+((e&&e.message)||'erro')+'). Abrindo a impressão como alternativa.');
    root.classList.remove('pdfmode');
    setTimeout(function(){window.print();},200);
  }finally{root.classList.remove('pdfmode');}
}
function printPdf(){savePdf();}
function shrink(file){
  return new Promise(function(res,rej){
    function fb(){var r=new FileReader();r.onload=function(){res(r.result);};r.onerror=function(){rej(new Error('leitura falhou'));};r.readAsDataURL(file);}
    var done=false,tm=setTimeout(function(){if(!done){done=true;fb();}},3000);
    try{
      var u=URL.createObjectURL(file),im=new Image();
      im.onload=function(){
        if(done)return;done=true;clearTimeout(tm);
        try{
          var m=1600,w=im.naturalWidth,h=im.naturalHeight,k=Math.min(1,m/Math.max(w,h));
          var c=document.createElement('canvas');c.width=Math.round(w*k);c.height=Math.round(h*k);
          var x=c.getContext('2d');x.fillStyle='#000';x.fillRect(0,0,c.width,c.height);x.drawImage(im,0,0,c.width,c.height);
          URL.revokeObjectURL(u);res(c.toDataURL('image/jpeg',0.82));
        }catch(e){fb();}
      };
      im.onerror=function(){if(done)return;done=true;clearTimeout(tm);fb();};
      im.src=u;
    }catch(e){if(!done){done=true;clearTimeout(tm);fb();}}
  });
}
function imgAr(d){return new Promise(function(res){var im=new Image(),t=setTimeout(function(){res(1.6);},2500);im.onload=function(){clearTimeout(t);res(im.naturalWidth/im.naturalHeight||1.6);};im.onerror=function(){clearTimeout(t);res(1.6);};im.src=d;});}
async function addPhotos(files,si){
  for(var i=0;i<files.length;i++){
    setStatus('Processando '+files[i].name+'...');
    try{
      var d=await shrink(files[i]),id='m'+uid(),ar=await imgAr(d),url=await upload(await dataBlob(d));
      snap();S.pool[id]=url;T().sections[si].items.push({k:'img',ref:id,ar:ar,alt:'',cap:''});touch();
    }catch(e){setStatus('Falha com “'+files[i].name+'”: '+(e&&e.message||'erro'));return;}
  }
  setStatus('');render();
}
function mediaUrl(id){return S.pool[id]||'';}
function posterOf(file){
  return new Promise(function(res){
    var done=false;function fin(v){if(!done){done=true;res(v);}}
    setTimeout(function(){fin({data:'',ar:0});},6000);
    try{
      var u=URL.createObjectURL(file),v=document.createElement('video');
      v.muted=true;v.playsInline=true;v.preload='metadata';
      v.onloadeddata=function(){try{v.currentTime=Math.min(2,(v.duration||2)/2);}catch(e){fin({data:'',ar:0});}};
      v.onseeked=function(){
        try{
          var k=Math.min(1,640/Math.max(v.videoWidth,v.videoHeight));
          var c=document.createElement('canvas');c.width=Math.round(v.videoWidth*k);c.height=Math.round(v.videoHeight*k);
          c.getContext('2d').drawImage(v,0,0,c.width,c.height);
          URL.revokeObjectURL(u);fin({data:c.toDataURL('image/jpeg',0.8),ar:v.videoWidth/v.videoHeight});
        }catch(e){fin({data:'',ar:0});}
      };
      v.onerror=function(){fin({data:'',ar:0});};
      v.src=u;
    }catch(e){fin({data:'',ar:0});}
  });
}
async function addVideos(files,si){
  for(var i=0;i<files.length;i++){
    var f=files[i];
    if(f.size>30*1024*1024){setStatus('“'+f.name+'” passa de 30 MB. Comprima o vídeo antes.');continue;}
    setStatus('Enviando '+f.name+'...');
    try{
      var url=await upload(f),pos=await posterOf(f),id='m'+uid(),cid='';
      S.pool[id]=url;if(pos.data){cid='m'+uid();S.pool[cid]=await upload(await dataBlob(pos.data));}
      snap();T().sections[si].items.push({k:'vid',ref:id,cover:cid,ar:pos.ar||0,cap:''});touch();
    }catch(e){setStatus('Falha com “'+f.name+'”: '+(e&&e.message||'erro'));return;}
  }
  setStatus('');render();
}
async function addCover(file,si,i){
  try{var d=await shrink(file),id='m'+uid(),url=await upload(await dataBlob(d));snap();S.pool[id]=url;T().sections[si].items[i].cover=id;touch();setStatus('');render();}
  catch(e){setStatus('Falha ao ler a capa.');}
}

/* ---------- eventos ---------- */
function commit(el){var p=el.getAttribute('data-p');if(!p)return;set(p,clean(el.innerHTML));touch();}
function goTab(i){cur=i;try{history.replaceState(null,'','#'+T().id);}catch(e){}render();window.scrollTo(0,0);}
function hashTab(){var h=location.hash.slice(1);for(var i=0;i<S.tabs.length;i++){if(S.tabs[i].id===h){cur=i;return;}}}
document.addEventListener('error',function(e){var t=e.target;if(t&&t.classList&&t.classList.contains('vthumb'))t.style.display='none';},true);
document.addEventListener('mousedown',function(e){if(e.target.closest&&e.target.closest('[data-act="fmt"]'))e.preventDefault();});
document.addEventListener('click',function(e){
  var vp=e.target.closest('.vplay');
  if(vp){
    var wrap=vp.closest('.vid'),vd=wrap.querySelector('video');
    if(!vd.getAttribute('src'))vd.src=mediaUrl(wrap.getAttribute('data-ref'));
    vd.controls=true;vp.hidden=true;
    try{var pr=vd.play();if(pr&&pr.catch)pr.catch(function(){});}catch(e2){}
    return;
  }
  var go=e.target.closest('[data-go]');
  if(go){e.preventDefault();var el=document.getElementById(go.getAttribute('data-go'));if(el&&el.scrollIntoView)el.scrollIntoView({behavior:'smooth',block:'start'});return;}
  var b=e.target.closest('[data-act]');
  if(!b){
    var sh=e.target.closest('.shot');
    if(sh&&!EM){var lb=document.getElementById('lb'),im=sh.querySelector('img');lb.querySelector('img').src=im.src;lb.querySelector('img').alt=im.alt;lb.hidden=false;return;}
    var cell=e.target.closest('.cell');
    if(cell){
      var key=cell.getAttribute('data-kit'),i=+cell.getAttribute('data-i'),j=+cell.getAttribute('data-j');
      kst[key]=kst[key]||{};
      kst[key][i]=(kst[key][i]===j)?undefined:j;
      var sec=cell.closest('.kitsec');
      Array.prototype.forEach.call(sec.querySelectorAll('.cell[data-i="'+i+'"]'),function(c){c.setAttribute('aria-pressed',kst[key][i]===(+c.getAttribute('data-j'))?'true':'false');});
      kitProg(sec);
    }
    return;
  }
  var act=b.getAttribute('data-act'),arr=b.getAttribute('data-arr'),i2=+b.getAttribute('data-i');
  switch(act){
    case 'tab':goTab(i2);break;
    case 'mode':if(!CAN)break;EM=!EM;render();window.scrollTo(0,0);break;
    case 'del':snap();get(arr).splice(i2,1);touch();render();break;
    case 'up':{snap();var a=get(arr),t=a[i2];a[i2]=a[i2-1];a[i2-1]=t;touch();render();break;}
    case 'down':{snap();var a2=get(arr),t2=a2[i2];a2[i2]=a2[i2+1];a2[i2+1]=t2;touch();render();break;}
    case 'add':snap();get(arr).push(mk(b.getAttribute('data-tpl')));touch();render();break;
    case 'addsec':{snap();var ns=mkSec(b.getAttribute('data-type'));T().sections.push(ns);touch();render();var el2=document.getElementById(ns.id);if(el2&&el2.scrollIntoView)el2.scrollIntoView({behavior:'smooth',block:'start'});break;}
    case 'dup':{snap();var c=JSON.parse(JSON.stringify(T()));c.id='t'+uid();c.name='Cópia de '+strip(T().name);S.tabs.splice(cur+1,0,c);cur++;touch();render();window.scrollTo(0,0);break;}
    case 'deltab':{if(S.tabs.length<2){setStatus('É preciso manter ao menos uma proposta.');break;}snap();S.tabs.splice(cur,1);cur=Math.max(0,cur-1);touch();render();window.scrollTo(0,0);break;}
    case 'sel':sel[T().id+'/'+b.getAttribute('data-sid')]=b.getAttribute('data-oid');render();break;
    case 'addon':{var sid=b.getAttribute('data-sid'),aid=b.getAttribute('data-aid'),sc=T().sections.filter(function(x){return x.id===sid;})[0];if(sc){var as=addSel(sc),ix=as.indexOf(aid);if(ix>-1)as.splice(ix,1);else as.push(aid);}render();break;}
    case 'cur':snap();T().hero.side.items.forEach(function(s,j){s.current=(j===i2)&&!s.current;});touch();render();break;
    case 'rmside':snap();T().hero.side=null;touch();render();break;
    case 'sidestairs':snap();T().hero.side={type:'stairs',items:[mk('step'),mk('step')]};touch();render();break;
    case 'sidepanel':snap();T().hero.side={type:'panel',title:'Novo bloco',items:['Primeiro item']};touch();render();break;
    case 'vlink':{
      var si=+b.getAttribute('data-si'),inp=app.querySelector('[data-vl="'+si+'"]'),u=(inp.value||'').trim();
      if(u.indexOf('https://')!==0&&u.indexOf('http://')!==0){setStatus('O link do vídeo precisa começar com https://');break;}
      snap();T().sections[si].items.push({k:'link',href:u,cap:'',cover:''});touch();render();break;
    }
    case 'fmt':{document.execCommand(b.getAttribute('data-cmd'));var ac=document.activeElement;if(ac&&ac.classList&&ac.classList.contains('ed'))commit(ac);break;}
    case 'undo':undo();break;
    case 'pdf':printPdf();break;
  }
});
app.addEventListener('input',function(e){
  var t=e.target;
  if(t.classList&&t.classList.contains('ed')){commit(t);return;}
  if(t.hasAttribute&&t.hasAttribute('data-n')){set(t.getAttribute('data-n'),parseFloat(t.value)||0);touch();}
  if(t.hasAttribute&&t.hasAttribute('data-t')&&t.tagName==='INPUT'){
    var p=t.getAttribute('data-t');set(p,t.value);touch();
    if(p.indexOf('S:tabs')===0)drawTabs();
    setTitle();
  }
  var sec=t.closest&&t.closest('.simsec');
  if(sec&&t.hasAttribute&&t.hasAttribute('data-f'))calcSim(sec);
  var sp=t.closest&&t.closest('.perdasec');
  if(sp&&t.hasAttribute&&t.hasAttribute('data-f'))calcPerda(sp);
});
app.addEventListener('change',function(e){
  var t=e.target;
  if(t.hasAttribute('data-r')){render();return;}
  if(t.hasAttribute('data-t')&&t.tagName==='SELECT'){snap();set(t.getAttribute('data-t'),t.value);touch();return;}
  if(t.getAttribute('data-c')==='panelopt'){
    snap();var a=get(t.getAttribute('data-arr')),oid=t.getAttribute('data-oid'),ix=a.indexOf(oid);
    if(t.checked&&ix<0)a.push(oid);if(!t.checked&&ix>-1)a.splice(ix,1);
    touch();render();return;
  }
  if(t.getAttribute('data-up')==='vid'){addVideos(Array.prototype.slice.call(t.files),+t.getAttribute('data-si'));t.value='';return;}
  if(t.getAttribute('data-up')==='img'){addPhotos(Array.prototype.slice.call(t.files),+t.getAttribute('data-si'));t.value='';return;}
  if(t.hasAttribute('data-cover')){var f=t.files&&t.files[0];if(f)addCover(f,+t.getAttribute('data-si'),+t.getAttribute('data-cover'));t.value='';}
});
app.addEventListener('focusin',function(e){if(e.target.classList&&e.target.classList.contains('ed'))snap();});
app.addEventListener('keydown',function(e){if(e.key==='Enter'&&!e.shiftKey&&e.target.classList&&e.target.classList.contains('ed'))e.preventDefault();});
app.addEventListener('paste',function(e){
  if(e.target.classList&&e.target.classList.contains('ed')){
    e.preventDefault();
    var tx=(e.clipboardData||window.clipboardData).getData('text/plain');
    document.execCommand('insertText',false,tx);
  }
});
window.addEventListener('scroll',updProg,{passive:true});
app.addEventListener('pointermove',function(e){
  var t=e.target.closest&&e.target.closest('.tiles li,.card,.optrow,.lcard,.lbox,.vi,.mi,.pcard,.addon,.stat2,.apost,.cursos,.tt .tr,.yn>div');
  if(t){var r=t.getBoundingClientRect();t.style.setProperty('--mx',(e.clientX-r.left)+'px');t.style.setProperty('--my',(e.clientY-r.top)+'px');}
});
document.addEventListener('keydown',function(e){if(e.key==='Escape'){var lb=document.getElementById('lb');if(lb)lb.hidden=true;}});
document.getElementById('lb').addEventListener('click',function(){this.hidden=true;});
window.addEventListener('hashchange',function(){var o=cur;hashTab();if(cur!==o){render();window.scrollTo(0,0);}});
window.addEventListener('beforeunload',function(e){if(dirty||saving){e.preventDefault();e.returnValue='';}});

/* ---------- início ---------- */
async function boot(){
  try{
    var r=await api('/api/proposals/'+encodeURIComponent(new URLSearchParams(location.search).get('id')||''));
    if(!r.ok)throw new Error(r.status);
    var d=await r.json();
    PID=d.id;CAN=d.can_edit;S=d.state;
  }catch(e){app.textContent='Não foi possível abrir a apresentação.';return;}
  normalize();
  hashTab();
  render();
  /* the access cookie lasts 15 min: keep it fresh so lazy images and videos keep loading in a long meeting */
  setInterval(function(){api('/api/me');},10*60000);
  document.addEventListener('visibilitychange',function(){if(!document.hidden)api('/api/me');});
}
boot();

/* ---------- calculadora de negociação ---------- */
(function(){
  var RATE=4.93;
  var st={valor:0,entrada:0,n:12,taxa:RATE};
  var ICON='<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="3" width="14" height="18" rx="2.5"/><path d="M8.5 7h7M8.5 11h.01M12 11h.01M15.5 11h.01M8.5 14.5h.01M12 14.5h.01M15.5 14.5h.01M8.5 18h.01M12 18h.01M15.5 18h.01"/></svg>';
  function num(v){v=String(v==null?'':v).trim();if(!v)return 0;if(v.indexOf(',')>-1)v=v.replace(/\./g,'').replace(',','.');return Math.max(0,parseFloat(v)||0);}
  function pmt(pv,n,i){if(pv<=0)return 0;if(i<=0)return pv/n;return pv*i/(1-Math.pow(1+i,-n));}
  function opcoes(){
    var t=T(),out=[];
    t.sections.forEach(function(s){
      if(s.type==='pricing'){var on=selAddons(s),tt=totalOf(s);s.opts.forEach(function(o){out.push({label:strip(o.label),v:+o.pix||0,cur:!on.length&&o===curOpt(s)});});
        if(on.length)out.push({label:strip(curOpt(s).label)+' + '+on.map(function(x){return strip(x.label);}).join(' + '),v:tt.pix,cur:true});}
      if(s.type==='ptable')(s.rows||[]).forEach(function(r){out.push({label:strip(r.name),v:+r.pix||0,cur:false});});
    });
    return out;
  }
  var btn=document.createElement('button');
  btn.type='button';btn.id='cxbtn';btn.title='Calculadora de negociação';btn.setAttribute('aria-label','Abrir calculadora de negociação');btn.innerHTML=ICON;
  var ov=document.createElement('div');
  ov.id='cxov';ov.hidden=true;ov.setAttribute('role','dialog');ov.setAttribute('aria-modal','true');ov.setAttribute('aria-label','Calculadora de negociação');
  document.body.appendChild(btn);document.body.appendChild(ov);

  function abrir(){
    var ops=opcoes(),c=ops.filter(function(o){return o.cur;})[0]||ops[0];
    if(!st.valor&&c)st.valor=c.v;
    draw(ops);ov.hidden=false;document.documentElement.classList.add('cxon');
    var f=ov.querySelector('[data-cx="valor"]');if(f)f.focus();
  }
  function fechar(){ov.hidden=true;document.documentElement.classList.remove('cxon');btn.focus();}

  function draw(ops){
    ops=ops||opcoes();
    var h='<div class="cxp"><div class="cxhd"><div><b>Calculadora de negociação</b><small>Uso interno. Não aparece no PDF.</small></div><button type="button" class="cxx" data-cxa="fechar" aria-label="Fechar">×</button></div>';
    h+='<div class="cxf"><label>Valor da proposta</label><input type="text" inputmode="decimal" data-cx="valor" value="'+(st.valor||'')+'" placeholder="64000">';
    if(ops.length)h+='<div class="cxchips">'+ops.map(function(o){return '<button type="button" class="cxc'+(o.v===st.valor?' on':'')+'" data-cxv="'+o.v+'">'+esc(o.label)+' · '+f0(o.v)+'</button>';}).join('')+'</div>';
    h+='</div>';
    h+='<div class="cxf"><label>Entrada do cliente</label><input type="text" inputmode="decimal" data-cx="entrada" value="'+(st.entrada||'')+'" placeholder="0">';
    h+='<div class="cxchips">'+[0,10,20,30,50].map(function(p){return '<button type="button" class="cxc" data-cxp="'+p+'">'+(p?p+'%':'Sem entrada')+'</button>';}).join('')+'</div></div>';
    h+='<div class="cxrow"><div class="cxf"><label>Parcelas no cartão</label><select data-cx="n">';
    for(var k=1;k<=12;k++)h+='<option value="'+k+'"'+(k===st.n?' selected':'')+'>'+k+'x</option>';
    h+='</select></div><div class="cxf"><label>Juros do cartão (% a.m.)</label><input type="text" inputmode="decimal" data-cx="taxa" value="'+String(st.taxa).replace('.',',')+'"></div></div>';
    h+='<div class="cxres" id="cxres"></div>';
    h+='<div class="cxtbl"><div class="cxth"><span>Vezes</span><span>Parcela</span><span>Total no cartão</span></div><div id="cxrows"></div></div>';
    h+='<p class="cxnote">Juros padrão de 4,93% a.m.: é o que reproduz o 12x das propostas. Ajuste para a taxa real da Kiwify ou do Asaas. Use 0 para parcelar sem juros.</p>';
    h+='</div>';
    ov.innerHTML=h;calc();
  }
  function calc(){
    var saldo=Math.max(0,st.valor-st.entrada),i=st.taxa/100;
    var parc=pmt(saldo,st.n,i),tot=parc*st.n;
    var cond=(st.entrada>0?'Entrada de '+f2(st.entrada)+(saldo>0?' + ':''):'')+(saldo>0?st.n+'x de '+f2(parc)+' no cartão':'');
    var r=document.getElementById('cxres');
    if(r)r.innerHTML='<div class="cxbig">'+(cond||'Preencha o valor da proposta')+'</div>'+
      '<div class="cxkv"><div><small>Saldo para o cartão</small><b>'+f2(saldo)+'</b></div><div><small>Total no cartão</small><b>'+f2(tot)+'</b></div><div><small>Total da negociação</small><b>'+f2(st.entrada+tot)+'</b></div></div>'+
      (st.entrada>st.valor&&st.valor>0?'<p class="cxwarn">A entrada é maior que o valor da proposta.</p>':'')+
      (cond?'<button type="button" class="cxcopy" data-cxa="copiar" data-txt="'+esc(cond)+'">Copiar condição</button>':'');
    var rows=document.getElementById('cxrows');
    if(rows){var h='';for(var k=1;k<=12;k++){var p=pmt(saldo,k,i);h+='<button type="button" class="cxtr'+(k===st.n?' on':'')+'" data-cxn="'+k+'"><span>'+k+'x</span><span>'+f2(p)+'</span><span>'+f2(p*k)+'</span></button>';}rows.innerHTML=h;}
  }
  btn.addEventListener('click',abrir);
  ov.addEventListener('click',function(e){
    var t=e.target;if(t===ov){fechar();return;}
    var b=t.closest&&t.closest('button');if(!b)return;
    if(b.getAttribute('data-cxa')==='fechar'){fechar();return;}
    if(b.hasAttribute('data-cxv')){st.valor=+b.getAttribute('data-cxv');draw();return;}
    if(b.hasAttribute('data-cxp')){st.entrada=Math.round(st.valor*(+b.getAttribute('data-cxp'))/100);ov.querySelector('[data-cx="entrada"]').value=st.entrada||'';calc();return;}
    if(b.hasAttribute('data-cxn')){st.n=+b.getAttribute('data-cxn');ov.querySelector('[data-cx="n"]').value=st.n;calc();return;}
    if(b.getAttribute('data-cxa')==='copiar'){
      var tx=b.getAttribute('data-txt'),ok=function(){b.textContent='Copiado';setTimeout(function(){b.textContent='Copiar condição';},1500);};
      if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(tx).then(ok,function(){prompt('Copie a condição:',tx);});else prompt('Copie a condição:',tx);
    }
  });
  ov.addEventListener('input',function(e){
    var k=e.target.getAttribute('data-cx');if(!k)return;
    if(k==='n')st.n=+e.target.value||12;else st[k]=num(e.target.value);
    if(k==='valor')Array.prototype.forEach.call(ov.querySelectorAll('[data-cxv]'),function(c){c.classList.toggle('on',+c.getAttribute('data-cxv')===st.valor);});
    calc();
  });
  ov.addEventListener('change',function(e){if(e.target.getAttribute('data-cx')==='n'){st.n=+e.target.value||12;calc();}});
  document.addEventListener('keydown',function(e){if(e.key==='Escape'&&!ov.hidden)fechar();});
  window.addEventListener('hashchange',function(){st.valor=0;});
  app.addEventListener('click',function(e){if(e.target.closest&&e.target.closest('[data-act="tab"],[data-act="sel"],[data-act="addon"]'))st.valor=0;},true);
  document.getElementById('tabs').addEventListener('click',function(e){if(e.target.closest&&e.target.closest('[data-act="tab"]'))st.valor=0;},true);
})();
})();
