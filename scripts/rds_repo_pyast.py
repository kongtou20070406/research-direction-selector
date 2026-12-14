"""Python AST static risk analyzer for whole-repo audit (stdlib only; companion to rds_repo_audit)."""
from __future__ import annotations
import ast,re,sys,warnings;from pathlib import Path;sys.dont_write_bytecode=True;((_HERE:=str(Path(__file__).resolve().parent))not in sys.path and sys.path.insert(0,_HERE))
import rds_repo_pyarg as _parg,rds_repo_scrub as _sc
_SNAPSHOT_DIRS,_PARITY_FILE_HINTS,_GENERIC_FN_NAMES=frozenset({"experiments","archive","archives","backup","backups","vendor","third_party"}),("guard","parity","causal","eval","verify","check","gate","audit"),frozenset({"main","run","cli","setup","load","save","parse","check","status","format","render","build","init","clean","reset","help","version","get","set","read","write","update","delete","list","show","export"})
_COMPS,_SCOPES,_BIND_N,_TA,_N,_At,_As,_AA,_Ca,_Co,_Ld,_St,_Fn,_AFn,_Cl,_Tu,_Im,_IF,_ic,_ga,_isa,_has_real_secret,_f,_disp_id,_bind_nm,_fn_param_names=_parg._COMPS,_parg._SCOPES,_parg._BIND_N,_parg._TA,_parg._N,_parg._At,_parg._As,_parg._AA,_parg._Ca,_parg._Co,_parg._Ld,_parg._St,_parg._Fn,_parg._AFn,_parg._Cl,_parg._Tu,ast.Import,ast.ImportFrom,ast.iter_child_nodes,getattr,isinstance,_sc.has_secret_raw,_parg._f,_parg._disp_id,_parg._bind_nm,_parg._fn_param_names
_EX_BIND,_fn_structural_tokens,_is_broad_exc,_SAFE_NM,_MSQ,_MST=(*_BIND_N,_ga(ast,"TypeVar",()),_ga(ast,"ParamSpec",()),_ga(ast,"TypeVarTuple",())),(lambda node:frozenset(f"{type(n).__name__}:{_ga(n,'attr','')}" for n in ast.walk(node))),(lambda e:e is None or(_isa(e,_N)and e.id in("Exception","BaseException"))or(_isa(e,_Tu)and any(_isa(x,_N)and x.id in("Exception","BaseException")for x in e.elts))),frozenset({"dict","list","set","tuple","int","str","float","bool","bytes","object","type","None","True","False","locals","vars","globals"}),_ga(ast,"MatchSequence",()),_ga(ast,"MatchStar",())
def _walk_scope(root,nested=None,*,live=False):
 stk=list(reversed(list(_ic(root))))
 while stk:
  if _isa(nd:=stk.pop(),_SCOPES):(nested.append(nd)if nested is not None else None)
  else:yield nd;stk.extend(reversed(list(nd.values[:next((j+1 for j,v in enumerate(nd.values)if _parg._cb(v)is(False if _isa(nd.op,ast.And)else True)),len(nd.values))])if(live and _isa(nd,ast.BoolOp))else(([nd.test,nd.body if tv else nd.orelse]if(tv:=_parg._cb(nd.test))is not None else list(_ic(nd)))if(live and _isa(nd,ast.IfExp))else(([nd.test,*(nd.body if tv else nd.orelse)]if(tv:=_parg._cb(nd.test))is not None else list(_ic(nd)))if(live and _isa(nd,ast.If))else(([nd.test,*nd.orelse]if _parg._cb(nd.test)is False else list(_ic(nd)))if(live and _isa(nd,_parg._Wh))else(([nd.left,*nd.comparators[:next((j+1 for j,(op,c)in enumerate(zip(nd.ops,nd.comparators))if _parg._ccmp(op,nd.left if j==0 else nd.comparators[j-1],c)is False),len(nd.comparators))]])if(live and _isa(nd,ast.Compare))else list(_ic(nd))))))))
_tgt_names=lambda t:({t.id}if _isa(t,_N)else(_tgt_names(t.value)if _isa(t,ast.Starred)else({nm for e_ in t.elts for nm in _tgt_names(e_)}if _isa(t,(_Tu,ast.List))else set())))
_mk_cls,_norm_nm,_MISS,_bi_m=(lambda cn:(cn,f"_{cn}",len(cn)+1)if cn else None),(lambda nm,ci:nm if not ci else((ci[0],nm)if(nm.startswith("__")and not nm.endswith("__"))else((ci[0],nm[ci[2]:])if(len(nm)>ci[2]+2 and nm.startswith(ci[1])and nm[ci[2]:ci[2]+2]=="__" and not nm.endswith("__"))else nm))),object(),(lambda ci:(lambda a:(f"{ci[1]}{a}" if(a.startswith("__")and not a.endswith("__"))else a))if ci else(lambda a:a))
def _reach_ids(stmts):
 rids,r_bsk,_cb,_wp=set(),[],_parg._const_bool,_parg._w_pure
 def _r(ss):
  for st in ss:
   rids.add(id(st))
   if _isa(st,(ast.Return,ast.Raise,ast.Break,ast.Continue)):return 1 if _isa(st,ast.Return)else(2 if _isa(st,ast.Raise)else((r_bsk and _parg._put(r_bsk[-1],0,True)),3)[1]if _isa(st,ast.Break)else 4)
   if _isa(st,ast.If):
    cur,hel,ek=st,False,1
    while True:
     rids.add(id(cur));tv=_cb(cur.test);(tv is not False and((ex:=_r(cur.body)),(ek:=(max(ek,ex)if ek else 0)if ex else 0)))
     if tv is True:hel=True;break
     if len(cur.orelse)==1 and _isa(cur.orelse[0],ast.If):cur=cur.orelse[0]
     else:hel,ex2=bool(cur.orelse),(_r(cur.orelse)if cur.orelse else 0);ek=(max(ek,ex2)if ek else 0)if ex2 else 0;break
    if hel and ek:return ek
   elif _isa(st,(ast.With,ast.AsyncWith))and(ex_w:=_r(st.body))in(1,3,4)and _wp(st):return ex_w
   elif _isa(st,_parg._TRY_ST):
    sb=[False]if st.finalbody else None;(r_bsk.append(sb)if sb is not None else None);ex_b=_r(st.body);ek=_r(st.orelse)if(not ex_b and st.orelse)else ex_b;[((rids.add(id(h)),(ex_h:=_r(h.body)),(ek:=(max(ek,ex_h)if ek else 0)if ex_h else 0)))for h in st.handlers];(r_bsk.pop()if sb is not None else None);ex_f=_r(st.finalbody)if st.finalbody else 0;(sb is not None and ex_f==0 and sb[0]and r_bsk and _parg._put(r_bsk[-1],0,True))
    if ex_f or ek:return ex_f or ek
   elif _parg._MATCH_ST and _isa(st,_parg._MATCH_ST):
    hir,ek=False,1
    for cs in st.cases:
     rids.add(id(cs));gtv=(_cb(cs.guard)if cs.guard is not None else True);(gtv is not False and((ex_c:=_r(cs.body)),(ek:=(max(ek,ex_c)if ek else 0)if ex_c else 0)))
     if _parg._is_irref_p(cs.pattern)and gtv is True:hir=True;break
    if hir and ek:return ek
   elif _isa(st,_parg._LOOP_ST):
    if(wtv:=(_cb(st.test)if _isa(st,_parg._Wh)else(False if(_isa(st,ast.For)and _parg._is_empty_iter(st.iter))else None)))is False:
     if st.orelse and(ex_o:=_r(st.orelse)):return ex_o
    elif((lb:=[False]),r_bsk.append(lb),(ex_l:=_r(st.body)),r_bsk.pop(),(ex_o:=_r(st.orelse)if(wtv is not True and st.orelse)else 0),(wtv is True and not lb[0])or(not lb[0]and ex_o))[5]:return(ex_l if ex_l in(1,2)else 2)if wtv is True else ex_o
  return 0
 _r(stmts);return rids
def _fb_lookup(fb,k):
 while fb is not None:
  ed,lf,lm,ck,fb=fb
  if k in ed or lf.get(k,-1)>=ck or lm.get(k,-1)>=ck:return(ed.get(k,0)|(1 if lf.get(k,-1)>=ck else 0)|(2 if lm.get(k,-1)>=ck else 0))
 return 0
def _bi_run(stmts,env,*,chk_dyn=False,mi=None,gn=("locals","vars"),locs=(),dmap=None,fb=None,globs=(),bud=None,gfb=None,ev_an=True,fut_ann=False):
 _m,_cb,dyn,clk,lf,lm,snap,ml,lst,ut,lpb,fnb,mut_z=(mi or(lambda a:a)),_parg._const_bool,False,[0],{},{},{},[],[],[],[64],[16],set(locs);_fbg=(lambda k:_fb_lookup(fb,k))if fb else(lambda k:0);_fbr=lambda x:_fbr(x[4])if(x is not None and x[4]is not None)else x;_get,_ud,_hb=(lambda k:env[k]if k in env else _fbg(k)),(lambda bu:[(env.pop(k,None)if pv is _MISS else env.__setitem__(k,pv),ml.append(k))for k,pv in reversed(bu)]),(lambda:bud is not None and bud.__setitem__(0,True));_pt=lambda ss:all(_isa(s,ast.Pass)or(_isa(s,_As)and all(_isa(t,_N)for t in s.targets)and(_isa(s.value,_Co)or(fb is None and _isa(s.value,_N)and _m(s.value.id)not in locs and s.value.id in _SAFE_NM)))for s in ss)
 def _set(k,v,u,may=None):old=_get(k);mut_z.add(k);((old|v)&1 and lf.__setitem__(k,clk[0]));((old|v)&2 and lm.__setitem__(k,clk[0]));(may is not None and(old|v)and may.__setitem__(k,may.get(k,0)|old|v));(old!=v and((u is not None and u.append((k,env.get(k,_MISS)))),[lp[4].setdefault(k,old)for lp in lst],(env.__setitem__(k,v)if(v or(fb and _fbg(k)))else env.pop(k,None)),ml.append(k)))
 _mrg,_ch_br,_ch_pf,_ch_fn=(lambda dfs,u,may:((nb:=len(dfs)),(cnt:={}),(acc:={}),[(cnt.__setitem__(k,cnt.get(k,0)+1),acc.__setitem__(k,acc.get(k,0)|v))for d in dfs for k,v in d.items()],[_set(k,v|(_get(k)if cnt[k]<nb else 0),u,may)for k,v in acc.items()])),(lambda ch,d:([((ch[1].get(k,0)<ch[3][0]and ch[0].__setitem__(k,ch[0].get(k,0)|_get(k))),ch[0].__setitem__(k,ch[0].get(k,0)|v),ch[1].__setitem__(k,ch[3][0]+1))for k,v in d.items()],ch[3].__setitem__(0,ch[3][0]+1))),(lambda ch,dt,bu,may,irref=True:[((ch[1].get(k,0)<ch[3][0]and(ch[0].__setitem__(k,ch[0].get(k,0)|_get(k)),ch[1].__setitem__(k,ch[3][0]))),_set(k,v if irref else(_get(k)|v),bu,may),ch[2].add(k))for k,v in dt.items()]),(lambda ch,bu,u,may:([(ch[1].get(k,0)<ch[3][0]and ch[0].__setitem__(k,ch[0].get(k,0)|_get(k)))for k in(ch[2]|set(ch[0]))],_ud(bu),[_set(k,v,u,may)for k,v in ch[0].items()]))
 def _reg(nd,u,may,dp):
  clk[0]+=1;sc_c,dm=clk[0],{}
  if _isa(nd,(_Fn,_AFn,ast.Lambda)):pa_,defs=(*nd.args.posonlyargs,*nd.args.args),nd.args.defaults;[_ev(e_,u,may,dp+1)for e_ in _ga(nd,"decorator_list",())];[(ek:=_ev(dv,u,may,dp+1))and dm.__setitem__(_m(a_.arg),ek)for a_,dv in zip(pa_[len(pa_)-len(defs):],defs)];[(dv is not None and(ek:=_ev(dv,u,may,dp+1))and dm.__setitem__(_m(a_.arg),ek))for a_,dv in zip(nd.args.kwonlyargs,nd.args.kw_defaults)];[_ev(e_,u,may,dp+1)for e_ in(*_ga(nd,"type_params",()),*([]if fut_ann else[*(a_.annotation for a_ in(*pa_,*nd.args.kwonlyargs,nd.args.vararg,nd.args.kwarg)if a_ and a_.annotation),*((nd.returns,)if _ga(nd,"returns",None)is not None else())]))]
  elif _isa(nd,_Cl):[_ev(e_,u,may,dp+1)for e_ in(*nd.decorator_list,*nd.bases,*(kw.value for kw in nd.keywords),*_ga(nd,"type_params",()))]
  elif _isa(nd,_COMPS):
   iv0=_ev_rhs(nd.generators[0].iter,u,may,dp+1);bc,cm,cts,dead=[],{},set(),False
   for ix,g_ in enumerate(nd.generators):
    iv=(iv0 if not ix else((m0:=len(bc)),(iv_:=_ev_rhs(g_.iter,bc,may,dp+1)),[cm.__setitem__(k,cm.get(k,0)|_get(k))for k,_ in bc[m0:]if k not in cts],iv_)[3])
    if _parg._is_empty_iter(g_.iter)or(cts.update(_m(nm)for nm in _tgt_names(g_.target)),_bind_t(g_.target,_je(iv),bc,may,dp+1),any(((m0:=len(bc)),_ev(ife,bc,may,dp+1,False),[cm.__setitem__(k,cm.get(k,0)|_get(k))for k,_ in bc[m0:]if k not in cts],_cb(ife)is False)[3]for ife in g_.ifs))[2]:dead=True;break
   (not dead and[_ev(e_,bc,may,dp+1,False)for e_ in((nd.key,nd.value)if _isa(nd,ast.DictComp)else(nd.elt,))]);df={k:_get(k)for k,_ in bc if k not in cts};_ud(bc);[_set(k,_get(k)|df.get(k,0)|cm.get(k,0),u,may)for k in(set(df)|set(cm))]
  (snap.__setitem__(id(nd),(sc_c,dm))if(os_:=snap.get(id(nd)))is None else([os_[1].__setitem__(k_,os_[1].get(k_,0)|v_)for k_,v_ in dm.items()],snap.__setitem__(id(nd),(min(os_[0],sc_c),os_[1]))))
 def _ev(e,u,may=None,dp=0,cd=True):
  nonlocal dyn
  if e is None or(dp>64 and((dyn:=True),_hb(),True)[2]):return 0
  if _isa(e,(_N,_At,_Ca,ast.NamedExpr)):return(_get(_m(e.id))if _isa(e.ctx,_Ld)else 0)if _isa(e,_N)else((1 if((_ev(e.value,u,may,dp+1,cd)&2)and e.attr in gn)else 0)if _isa(e,_At)else(((fk:=_ev(e.func,u,may,dp+1,cd)),[_ev(a_,u,may,dp+1,cd)for a_ in e.args],[_ev(kw.value,u,may,dp+1,cd)for kw in e.keywords],(cd and chk_dyn and all(_isa(a_,ast.Starred)and not(_isa(a_.value,(_Tu,ast.List,ast.Set))and(fl_:=_flat(a_.value.elts))is not None and any(not _isa(z,ast.Starred)for z in fl_))for a_ in e.args)and all(kw.arg is None and not(_isa(kw.value,ast.Dict)and any(k is not None for k in kw.value.keys))for kw in e.keywords)and(fk&1)and(dyn:=True)),0)[4]if _isa(e,_Ca)else((vk:=_ev(e.value,u,may,dp+1,cd)),(_isa(e.target,_N)and _set(_m(e.target.id),vk,u,may)),vk)[2]))
  if _isa(e,ast.IfExp):_ev(e.test,u,may,dp+1,cd);tv=_cb(e.test);return _ev(e.body if tv else e.orelse,u,may,dp+1,cd)if tv is not None else((b1:=[]),(b2:=[]),(k1:=_ev(e.body,b1,may,dp+1,cd)),(d1:={k:_get(k)for k,_ in b1}),_ud(b1),(k2:=_ev(e.orelse,b2,may,dp+1,cd)),(d2:={k:_get(k)for k,_ in b2}),_ud(b2),_mrg((d1,d2),u,may),k1|k2)[-1]
  if _isa(e,ast.BoolOp):
   ia=_isa(e.op,ast.And);scv,ctv=(False,True)if ia else(True,False);df_,bu,bm_,rk,li=True,[],{},0,len(e.values)-1
   for ix,v in enumerate(e.values):
    m0=len(bu);vk=_ev(v,u if df_ else bu,may,dp+1,cd);(not df_ and[bm_.__setitem__(k,bm_.get(k,0)|_get(k))for k,_ in bu[m0:]]);cv=_cb(v);(cv is None and fb is None and _isa(w_:=v.value if _isa(v,ast.NamedExpr)else v,_N)and w_.id in gn and _m(w_.id)not in mut_z and(cv:=True));((ix==li and(rk:=rk|vk))if ia else(cv is not False and(rk:=rk|vk)));(cv is not ctv and df_ and(df_:=False))
    if cv is scv:break
   (bu and((df:={k:_get(k)for k,_ in bu}),_ud(bu),[_set(k,_get(k)|df.get(k,0)|bm_.get(k,0),u,may)for k in(set(df)|set(bm_))]));return rk
  if _isa(e,ast.Compare)and len(e.comparators)>1:_ev(e.left,u,may,dp+1,cd);_ev(e.comparators[0],u,may,dp+1,cd);bc,bm_,df_=[],{},[True];next((None for ix,(op_,c_)in enumerate(zip(e.ops,e.comparators))if((ix and((m0:=len(bc)),_ev(c_,u if df_[0]else bc,may,dp+1,cd),(not df_[0]and[bm_.__setitem__(k,bm_.get(k,0)|_get(k))for k,_ in bc[m0:]]))),((cv:=_parg._ccmp(op_,e.left if ix==0 else e.comparators[ix-1],c_))is not True and df_[0]and df_.__setitem__(0,False)),cv is False)[2]),None);(bc and((df:={k:_get(k)for k,_ in bc}),_ud(bc),[_set(k,_get(k)|df.get(k,0)|bm_.get(k,0),u,may)for k in(set(df)|set(bm_))]));return 0
  if _isa(e,_SCOPES):(_reg(e,u,may,dp)if(cd or _isa(e,_COMPS))else None);return 0
  q=[x_ for k_,v_ in reversed(list(zip(e.keys,e.values)))for x_ in((v_,k_)if k_ is not None else(v_,))]if _isa(e,ast.Dict)else list(reversed(list(_ic(e))))
  while q:(_ev(x_,u,may,dp+1,cd)if _isa(x_:=q.pop(),(_At,_Ca,ast.NamedExpr,ast.IfExp,ast.BoolOp,ast.Compare,_SCOPES))else(q.extend(y_ for k_,v_ in reversed(list(zip(x_.keys,x_.values)))for y_ in((v_,k_)if k_ is not None else(v_,)))if _isa(x_,ast.Dict)else(q.extend(reversed(list(_ic(x_))))if not _isa(x_,(_N,_Co))else None)))
  return 0
 def _flat(es):
  nonlocal dyn
  out,q,st=[],[*reversed(es)],0
  while q:
   if _isa(x_:=q.pop(),ast.Starred)and _isa(x_.value,(_Tu,ast.List)):
    if(st:=st+1)>512:dyn=True;_hb();return None
    q.extend(reversed(x_.value.elts))
   else:out.append(x_)
  return out
 _je,_ev_rhs,_del_t=(lambda iv:0 if not(_isa(iv,list)and iv)else([_je([x_[i_]for x_ in iv])for i_ in range(len(iv[0]))]if all(_isa(x_,list)and len(x_)==len(iv[0])for x_ in iv)else((r_:=0),[r_:=r_|x_ for x_ in iv if _isa(x_,int)],r_)[2])),(lambda e,u,may,dp:([_ev_rhs(x,u,may,dp+1)for x in fl]if(_isa(e,(_Tu,ast.List))and dp<=64 and((fl:=_flat(e.elts))is not None)and not any(_isa(x,ast.Starred)for x in fl))else _ev(e,u,may,dp))),(lambda t,u,may,dp:(_set((mk:=_m(t.id)),1 if((fb is None or mk in globs)and mk in gn)else 0,u,may)if _isa(t,_N)else([_del_t(x,u,may,dp)for x in t.elts]if _isa(t,(_Tu,ast.List))else _ev(t,u,may,dp))))
 _bind_t=lambda t,rv,u,may,dp:(_set(_m(t.id),rv if _isa(rv,int)else 0,u,may)if _isa(t,_N)else(([_bind_t(te,re_,u,may,dp)for te,re_ in zip(t.elts,rv)]if not sis else((si:=sis[0]),(tl:=len(t.elts)-1-si),[_bind_t(te,re_,u,may,dp)for te,re_ in zip(t.elts[:si],rv[:si])],_bind_t(t.elts[si].value,0,u,may,dp),(tl and[_bind_t(te,re_,u,may,dp)for te,re_ in zip(t.elts[si+1:],rv[len(rv)-tl:])])))if(_isa(t,(_Tu,ast.List))and _isa(rv,list)and(((sis:=[i for i,x in enumerate(t.elts)if _isa(x,ast.Starred)]),not sis and len(t.elts)==len(rv))[1]or(len(sis)==1 and len(rv)>=len(t.elts)-1)))else(_ev(t,u,may,dp),[_set(_m(nm),0,u,may)for nm in _tgt_names(t)])))
 _bind_p=lambda p,v,u,may:(((p.pattern is not None and _bind_p(p.pattern,v,u,may)),(p.name and _set(_m(p.name),v if _isa(v,int)else 0,u,may)))if(_parg._MA and _isa(p,_parg._MA))else(([_bind_p(pe,ve,u,may)for pe,ve in zip(p.patterns,v)]if not sis else((si:=sis[0]),(tl:=len(p.patterns)-1-si),[_bind_p(pe,ve,u,may)for pe,ve in zip(p.patterns[:si],v[:si])],(p.patterns[si].name and _set(_m(p.patterns[si].name),0,u,may)),(tl and[_bind_p(pe,ve,u,may)for pe,ve in zip(p.patterns[si+1:],v[len(v)-tl:])])))if(_MSQ and _isa(p,_MSQ)and _isa(v,list)and(((sis:=[i for i,x in enumerate(p.patterns)if _MST and _isa(x,_MST)]),not sis and len(p.patterns)==len(v))[1]or(len(sis)==1 and len(v)>=len(p.patterns)-1)))else(((dfs:=[]),[((b_:=[]),_bind_p(ap,v,b_,may),dfs.append({k:_get(k)for k,_ in b_}),_ud(b_))for ap in p.patterns],_mrg(dfs,u,may))if(_parg._MO and _isa(p,_parg._MO))else[_set(_m(nm),0,u,may)for n_ in(p,*_walk_scope(p))if _isa(n_,_BIND_N)and _isa((nm:=_bind_nm(n_)),str)])))
 def _lp_m(lp,di,hi,ci):[lp[di].__setitem__(k,lp[di].get(k,lp[4].get(k,0)if lp[hi]else 0)|_get(k))for k in set(ml[lp[ci]:])];lp[hi],lp[ci]=True,len(ml)
 def _run(ss,u,may=None,dp=0):
  nonlocal dyn
  if dp>48:dyn=True;_hb();return 0
  for st in ss:
   if _isa(st,_Im):[_set(_m(a.asname or a.name.split(".")[0]),2 if a.name=="builtins" else 0,u,may)for a in st.names]
   elif _isa(st,_IF):[_set(_m(a.asname or a.name),1 if(st.module=="builtins" and st.level==0 and a.name in gn)else 0,u,may)for a in st.names if a.name!="*"]
   elif _isa(st,(_Fn,_AFn,_Cl))or(_TA and _isa(st,_TA)):_reg(st,u,may,dp);(_set(_m(st.name),0,u,may)if _isa(st.name,str)else(_isa(st.name,_N)and _set(_m(st.name.id),0,u,may)))
   elif _isa(st,(_As,_AA)):rv=_ev_rhs(st.value,u,may,dp+1)if st.value is not None else 0;[_bind_t(t,rv,u,may,dp+1)for t in((st.targets if _isa(st,_As)else(st.target,))if st.value is not None else())];(_isa(st,_AA)and st.value is None and not _isa(st.target,_N)and _ev(st.target,u,may,dp+1));(_isa(st,_AA)and ev_an and _ev(st.annotation,u,may,dp+1))
   elif _isa(st,ast.AugAssign):_ev(st.target,u,may,dp+1);_ev(st.value,u,may,dp+1);(_isa(st.target,_N)and _set(_m(st.target.id),0,u,may))
   elif _isa(st,ast.Delete):[_del_t(t,u,may,dp+1)for t in st.targets]
   elif _isa(st,(ast.Return,ast.Raise,ast.Break,ast.Continue)):return(_ev(st,u,may,dp+1),1)[1]if _isa(st,(ast.Return,ast.Raise))else(((lst and _lp_m(lst[-1],0,2,5)),2)[1]if _isa(st,ast.Break)else((lst and _lp_m(lst[-1],1,3,6)),3)[1])
   elif _isa(st,ast.If):
    bue,ch,exs,ci_=[],({},{},set(),[0]),[],st
    while True:
     (_ev(ci_.test,u,may,dp+1)if ci_ is st else((bt:=[]),_ev(ci_.test,bt,may,dp+1),(dt:={k:_get(k)for k,_ in bt}),_ud(bt),_ch_pf(ch,dt,bue,may,True)))
     tv=_cb(ci_.test);(tv is not False and((b1:=[]),(ex1:=_run(ci_.body,b1,may,dp+1)),(d1:={k:_get(k)for k,_ in b1}),_ud(b1),(_ch_br(ch,d1)if not ex1 else exs.append(ex1))))
     if tv is True:break
     if len(ci_.orelse)==1 and _isa(ci_.orelse[0],ast.If):ci_=ci_.orelse[0]
     else:b2=[];ex2=_run(ci_.orelse,b2,may,dp+1)if ci_.orelse else 0;d2={k:_get(k)for k,_ in b2};_ud(b2);(_ch_br(ch,d2)if not ex2 else exs.append(ex2));break
    if not ch[3][0]:_ud(bue);return exs[0]if exs else 1
    _ch_fn(ch,bue,u,may)
   elif _parg._MATCH_ST and _isa(st,_parg._MATCH_ST):
    sv=_ev_rhs(st.subject,u,may,dp+1);ch,exs,hir,bum=({},{},set(),[0]),[],False,[]
    for cs in st.cases:
     bc,bg=[],[];_bind_p(cs.pattern,sv,bc,may);pbf={k:_get(k)for k,_ in bc};(cs.guard is not None and _ev(cs.guard,bg,may,dp+1));gtv=(_cb(cs.guard)if cs.guard is not None else True);gdf={k:_get(k)for k,_ in bg};dc=None;exc=1;(gtv is not False and((bb:=[]),(exc:=_run(cs.body,bb,may,dp+1)),(dc:={k:_get(k)for k,_ in(*bc,*bg,*bb)}),_ud(bb)));_ud(bg);_ud(bc);(gtv is not False and(_ch_br(ch,dc)if not exc else exs.append(exc)));irr=_parg._is_irref_p(cs.pattern)
     if irr and gtv is True:hir=True;break
     _ch_pf(ch,{**pbf,**gdf},bum,may,irr)
    (not hir and _ch_br(ch,{}))
    if not ch[3][0]:_ud(bum);return exs[0]if exs else 1
    _ch_fn(ch,bum,u,may)
   elif _isa(st,_parg._LOOP_ST):
    if(wtv:=(_cb(st.test)if _isa(st,_parg._Wh)else(False if(_isa(st,ast.For)and _parg._is_empty_iter(st.iter))else None)))is False:
     (_isa(st,_parg._Wh)and _ev(st.test,u,may,dp+1))
     if st.orelse and(exo:=_run(st.orelse,u,may,dp+1)):return exo
    else:
     iv_f=(_ev_rhs(st.iter,u,may,dp+1)if not _isa(st,_parg._Wh)else 0);iov,itn={},0
     while True:
      bi_,bb=[],[];[_set(k,v,bi_,may)for k,v in iov.items()];m0=len(ml);lp=[{},{},False,False,{},m0,m0];lst.append(lp);(_ev(st.test,bb,may,dp+1)if _isa(st,_parg._Wh)else _bind_t(st.target,_je(iv_f),bb,may,dp+1));exl=_run(st.body,bb,may,dp+1);lst.pop();endk={k:_get(k)for k in lp[4]}if exl==0 else{};_ud(bb);_ud(bi_);chg=False;[((bv:=iov[k]if k in iov else _get(k)),(nv:=bv|(endk.get(k,0)if exl==0 else 0)|(lp[1].get(k,0)if lp[3]else 0)),nv!=bv and(iov.__setitem__(k,nv),(chg:=True)))for k in(set(endk)|set(lp[1]))]
      if not chg or(((itn:=itn+1)>=16 or lpb[0]<=0)and((dyn:=True),_hb(),True)[2])or lpb.__setitem__(0,lpb[0]-1):break
     if wtv is True and not lp[2]:return 1
     iov_x=dict(iov);(wtv is not True and _isa(st,_parg._Wh)and((buw:=[]),[_set(k,v,buw,may)for k,v in iov.items()],_ev(st.test,buw,may,dp+1),iov_x.update({k:_get(k)for k,_ in buw}),_ud(buw)))
     if wtv is True:[_set(k,lp[0][k]if k in lp[0]else iov[k],u,may)for k in set(iov)|set(lp[0])]
     elif st.orelse and not lp[2]:
      [_set(k,v,u,may)for k,v in iov_x.items()]
      if(exo:=_run(st.orelse,u,may,dp+1)):return exo
     else:bo=[];[_set(k,v,bo,may)for k,v in iov_x.items()];exo=_run(st.orelse,bo,may,dp+1)if st.orelse else 0;do_={k:_get(k)for k,_ in bo};_ud(bo);([_set(k,lp[0][k]if k in lp[0]else iov[k],u,may)for k in set(iov)|set(lp[0])]if(lp[2]and exo)else[_set(k,(do_[k]if k in do_ else _get(k))|((lp[0][k]if k in lp[0]else iov.get(k,_get(k)))if lp[2]else 0),u,may)for k in(set(do_)|(set(lp[0])if lp[2]else set()))])
   elif _isa(st,(ast.With,ast.AsyncWith)):
    bw,wm=[],{};[(_ev(it_.context_expr,bw,wm,dp+1),((_ev(ov_,bw,wm,dp+1)if not _isa(ov_,_N)else None),[_set(_m(nm),0,bw,wm)for nm in _tgt_names(ov_)])if(ov_:=it_.optional_vars)is not None else None)for it_ in st.items];exw=_run(st.body,bw,wm,dp+1);dw={k:_get(k)for k,_ in bw};_ud(bw)
    if exw and _parg._w_pure(st):return exw
    [_set(k,_get(k)|dw.get(k,0)|wm.get(k,0),u,may)for k in set(dw)|set(wm)]
   elif _isa(st,_parg._TRY_ST):
    m0=len(ml);tfl=([{},{},False,False,{},m0,m0]if st.finalbody else None);(tfl is not None and lst.append(tfl));bb,tm,hm,ch,exs,btm=[],{},{},({},{},set(),[0]),[],[];exb=_run(st.body,bb,tm,dp+1);(not exb and st.orelse and(exb:=_run(st.orelse,bb,tm,dp+1)));db={k:_get(k)for k,_ in bb};_ud(bb);(_ch_br(ch,db)if not exb else exs.append(exb));(st.handlers and(_ch_pf(ch,tm,btm,None,False),[((h.type is not None and((bht:=[]),_ev(h.type,bht,hm,dp+1),(dht:={k:_get(k)for k,_ in bht}),_ud(bht),_ch_pf(ch,dht,btm,None,False))),(bh:=[]),(h.name and _set(_m(h.name),0,bh,hm)),(exh:=(_run([ast.Try(body=h.body,handlers=[],orelse=[],finalbody=[ast.Delete(targets=[ast.Name(id=h.name,ctx=ast.Del())])])],bh,hm,dp+1)if(h.name and((fb is None or _m(h.name)in globs)and _m(h.name)in gn))else _run(h.body,bh,hm,dp+1))),(h.name and _set((mk:=_m(h.name)),1 if((fb is None or mk in globs)and mk in gn)else 0,bh,hm)),(dh:={k:_get(k)for k,_ in bh}),_ud(bh),(_ch_br(ch,dh)if not exh else exs.append(exh)))for h in st.handlers]));(tfl is not None and lst.pop());[(ch[1].get(k,0)<ch[3][0]and ch[0].__setitem__(k,ch[0].get(k,0)|_get(k)))for k in(ch[2]|set(ch[0]))];_ud(btm);ftm=ch[0]if ch[3][0]else{};(may is not None and[may.__setitem__(k,may.get(k,0)|v)for d_ in(tm,hm)for k,v in d_.items()])
    if st.finalbody:
     fres,can_ex={},(not(_pt(st.body)and _pt(st.orelse)))or bool(st.handlers)or bool(exs)
     def _ef(mp,ix=False):
      nonlocal dyn
      return fres[fk]if(fk:=tuple(sorted((k,v)for k,v in mp.items()if v!=_get(k))))in fres else(((dyn:=True),_hb(),(0,{}))[2]if(not ix and fnb[0]<=0)else((not ix and fnb.__setitem__(0,fnb[0]-1)),(bf_:=[]),[_set(k,v,bf_,may)for k,v in mp.items()],(exf_:=_run(st.finalbody,bf_,may,dp+1)),(df_:={k:_get(k)for k,_ in bf_}),_ud(bf_),fres.__setitem__(fk,(exf_,df_)),(exf_,df_))[7])
     exm={k:_get(k)|tm.get(k,0)|hm.get(k,0)|ftm.get(k,0)|(tfl[0].get(k,0)if tfl[2]else 0)|(tfl[1].get(k,0)if tfl[3]else 0)for k in(set(tm)|set(hm)|set(ftm)|set(tfl[0])|set(tfl[1]))};(exf,exft,dft)=((_ef(exm,True)[0],*(_ef(ftm)if ch[3][0]else(0,{})))if can_ex else((r_:=(_ef(ftm,True)if ch[3][0]else(0,{}))),r_[0],r_[0],r_[1])[1:]);exbk,dfbk=(_ef(tfl[0])if tfl[2]else(0,{}));exct,dfct=(_ef(tfl[1])if tfl[3]else(0,{}));(lst and tfl[2]and not exbk and((bc_:=[]),[_set(k,v,bc_,may)for k,v in dfbk.items()],_lp_m(lst[-1],0,2,5),_ud(bc_)));(lst and tfl[3]and not exct and((cc_:=[]),[_set(k,v,cc_,may)for k,v in dfct.items()],_lp_m(lst[-1],1,3,6),_ud(cc_)))
     if exf or not ch[3][0]or exft:return exf or exft or(exs[0]if exs else 1)
     [_set(k,v,u,may)for k,v in dft.items()]
    elif not ch[3][0]:return exs[0]if exs else 1
    else:[_set(k,v,u,may)for k,v in ftm.items()]
   else:_ev(st,u,may,dp+1)
  return 0
 mfb=_fbr(gfb if gfb is not None else fb);[(ut.append((k,env.get(k,_MISS))),(env.__setitem__(k,0)if(fb and _fbg(k))else env.pop(k,None)))for k in locs if _get(k)];(mfb is not None and[(mv:=_fb_lookup(mfb,k))!=_get(k)and(ut.append((k,env.get(k,_MISS))),(env.__setitem__(k,mv)if(mv or(fb and _fbg(k)))else env.pop(k,None)))for k in globs]);[((_get(k)!=v and(ut.append((k,env.get(k,_MISS))),env.__setitem__(k,v))),(v&1 and lf.__setitem__(k,0)),(v&2 and lm.__setitem__(k,0)))for k,v in(dmap.items()if dmap else())];_run(stmts,ut);end_d={k:_get(k)for k,_ in ut if k not in globs};_ud(ut);return dyn,end_d,lf,lm,snap
def _mk_sw(end_d,lf,lm):evf,evm={},{};[evf.setdefault(c,[]).append(k)for k,c in lf.items()];[evm.setdefault(c,[]).append(k)for k,c in lm.items()];return end_d,evf,evm,max((max(evf,default=-1),max(evm,default=-1)))
def _bkt_ord(chs,sn):bkt,mx={},0;[((ck:=sn[id(c)][0]if id(c)in sn else 0),bkt.setdefault(ck,[]).append(c),(ck>mx and(mx:=ck)))for c in chs];return[c for ck in range(mx+1)for c in bkt.get(ck,())]
def _resolve_fn_bi(fn,mod_fb,fn_cls,cache,bud=None,fut_ann=False):
 ch,cur=[],fn
 while(fm_:=fn_cls.get(id(cur)))and _isa(fm_,tuple)and len(fm_)==4 and fm_[3]is not None:ch.append(fm_[3]);cur=fm_[3]
 if not ch:fm_=fn_cls.get(id(fn));return(mod_fb[:3]+(fm_[1]if(_isa(fm_,tuple)and len(fm_)>=3)else 0,None)),(fm_[2]if(_isa(fm_,tuple)and len(fm_)>=3)else None)
 ch.reverse();cur_fb,cur_sn,prev_sc=None,None,None
 for sc in ch:
  if id(sc)in cache:cur_fb,cur_sn,cb_,prev_sc=(*cache[id(sc)],sc);(cb_ and bud is not None and bud.__setitem__(0,True));continue
  fm_,ck_s,sb_=fn_cls.get(id(sc)),(cur_sn[id(sc)][0]if(cur_sn and id(sc)in cur_sn)else 0),[False];ci_,tc_,dm_=fm_[:3]if(_isa(fm_,tuple)and len(fm_)>=3)else(None,0,None);p_fb=(mod_fb[:3]+(tc_,None))if cur_fb is None else((cur_fb[:3]+(ck_s,cur_fb[4]))if not _isa(prev_sc,_Cl)else cur_fb);p_dm=(cur_sn[id(sc)][1]if(cur_sn and id(sc)in cur_sn)else dm_);_m=_bi_m(ci_)
  if _isa(sc,_Cl):cm_=_bi_m(_mk_cls(sc.name.lstrip("_")));c_gl={cm_(nm)for n in _walk_scope(sc)if _isa(n,ast.Global)for nm in n.names};_,ed,lf,lm,sn=_bi_run(sc.body,{},mi=cm_,gn=("locals","vars"),fb=p_fb,globs=c_gl,bud=sb_,ev_an=not fut_ann,fut_ann=fut_ann);nxt_fb=p_fb
  else:inn_=[];ns_=[n for s_ in sc.body for n in((inn_.append(s_)or())if _isa(s_,_SCOPES)else(s_,*_walk_scope(s_,inn_)))];gl_o={_m(nm)for n in ns_ if _isa(n,ast.Global)for nm in n.names};gn_=gl_o|{_m(nm)for n in ns_ if _isa(n,ast.Nonlocal)for nm in n.names};locs_=({_m(n.id)for n in ns_ if _isa(n,_N)and _isa(n.ctx,_St)}|{_m(nm)for nm in _fn_param_names(sc.args)}|{_m(nm)for n in ns_ if _isa(n,_BIND_N)and _isa((nm:=_bind_nm(n)),str)}|{_m(a.asname or a.name.split(".")[0])for n in ns_ if _isa(n,(_Im,_IF))for a in n.names if a.name!="*"}|{_m(c.name)for c in inn_ if _isa(c,(_Fn,_AFn,_Cl))}|{_m(c.name.id)for c in inn_ if _TA and _isa(c,_TA)and _isa(c.name,_N)})-gn_;_,ed,lf,lm,sn=_bi_run(sc.body,{},mi=_m,gn=("locals","vars"),locs=locs_,dmap=p_dm,fb=p_fb,globs=gl_o,bud=sb_,ev_an=False,fut_ann=fut_ann);nxt_fb=(ed,lf,lm,0,p_fb)
  (sb_[0]and bud is not None and bud.__setitem__(0,True));cache[id(sc)]=(nxt_fb,sn,sb_[0]);cur_fb,cur_sn,prev_sc=nxt_fb,sn,sc
 ck,dm=cur_sn[id(fn)]if(cur_sn and id(fn)in cur_sn)else(0,None);return((cur_fb[:3]+(ck,cur_fb[4]))if(cur_fb and not _isa(ch[-1],_Cl))else cur_fb),dm
def _nested_free(subs,l_bi,g_bi=None,cls_info=None,fb=None,bud=None,fut_ann=False):
 out,priv,dyn_l,bc,cur_l,cur_g,stk=set(),{},False,{},({"locals":1,"vars":1,"globals":1}if g_bi else({}if fb else{"locals":1,"vars":1})),({"globals":1}if g_bi else None),[]
 _in_b,_ps,_pp,_emit,_wsh,_ud_e,_ap_e=(lambda nm,ex=None:(nm in bc)or(ex is not None and nm in ex)),(lambda s:[bc.__setitem__(k,bc.get(k,0)+1)for k in s]),(lambda s:[bc.pop(k)if bc[k]==1 else bc.__setitem__(k,bc[k]-1)for k in s]),(lambda k:(priv.setdefault(k[0],set()).add(k[1])if _isa(k,tuple)else out.add(k))),(lambda e:(e,)if _isa(e,_SCOPES)else(e,*_walk_scope(e,hi_:=[]),*hi_)),(lambda d,bu:[d.pop(k,None)if pv is _MISS else d.__setitem__(k,pv)for k,pv in reversed(bu)]),(lambda d,ed,bu,k0=False:[(bu.append((k,d.get(k,_MISS))),(d.__setitem__(k,v)if(v or k0)else d.pop(k,None)))for k,v in ed.items()])
 _ops={"P":lambda i:_pp(i[1]),"PS":lambda i:_ps(i[1]),"A":lambda i:i[1].add(i[2]),"BA":lambda i:_ap_e(i[1],i[2],i[3],i[4]),"BU":lambda i:_ud_e(i[1],i[2]),"CGN":lambda i:((g_bi and[_emit(nm)for nm in i[1]]),[_emit(nm)for nm in i[2]if not _in_b(nm)]),"CD":lambda i:[i[2].update({_norm_nm(nm,i[4])for nm in _tgt_names(t)}-i[3])for t in i[1]],"CR":lambda i:[i[2].difference_update(_norm_nm(nm,i[3])for nm in _tgt_names(t))for t in i[1]],"CE":lambda i:[i[2].difference_update(_norm_nm(nm,i[3])for nm in _tgt_names(t))for n in _walk_scope(i[1])if _isa(n,ast.Delete)for t in n.targets],"FT":lambda i:(_ps(i[3]),[_emit(k)for n in i[1]if id(n)in i[2]and((_isa(n,_N)and _isa(n.ctx,_Ld)and not _in_b(k:=_norm_nm(n.id,i[5]),i[4]))or(_isa(n,ast.NamedExpr)and _isa(n.target,_N)and not _in_b(k:=_norm_nm(n.target.id,i[5]),i[4])))]),"FB":lambda i:(_ps(i[3]),[_emit(k)for n in i[1]if id(n)not in i[2]and _isa(n,_N)and _isa(n.ctx,_Ld)and not _in_b(k:=_norm_nm(n.id,i[4]))]),"CTA":lambda i:stk.extend(("SS",st,i[2],False,i[3],i[4],i[5])for st in reversed(i[1]))}
 def _push_sw(chs,bi,cur_d,ex,io,ci,g_on,k0=False):ed,lf,lm,sn=bi;_,evf,evm,mc=_mk_sw(ed,lf,lm);us=[];sw=[mc,evf,evm,us,cur_d];stk.append(("BU",cur_d,us));[(stk.append(("SS",ch,ex,io,ci,g_on and(id(ch)in sn),sn)),(ck and stk.append(("SW",ck,sw))))for ch in _bkt_ord(chs,sn)for ck in(sn[id(ch)][0]if id(ch)in sn else 0,)];stk.append(("BA",cur_d,ed,us,k0))
 if g_bi and l_bi:_,evf,evm,mc=_mk_sw(*l_bi[:3]);usl=[];swl=[mc,evf,evm,usl,cur_l];_,gvf,gvm,gmc=_mk_sw(*g_bi[:3]);usg=[];swg=[gmc,gvf,gvm,usg,cur_g];gsn,lsn=g_bi[3],l_bi[3];stk.extend((("BU",cur_l,usl),("BU",cur_g,usg)));[(stk.append(("SS",ch,None,True,cls_info,id(ch)in gsn,gsn)),(ck and stk.append(("SW",ck,swg))),(lk and stk.append(("SW",lk,swl))))for ch in _bkt_ord(subs,gsn)for ck,lk in((gsn[id(ch)][0]if id(ch)in gsn else 0,lsn[id(ch)][0]if id(ch)in lsn else 0),)];stk.extend((("BA",cur_g,g_bi[0],usg,False),("BA",cur_l,l_bi[0],usl,False)))
 elif l_bi:_push_sw(subs,l_bi,cur_l,None,True,cls_info,False,bool(fb))
 else:stk=[("SS",sc,None,True,cls_info,False,{})for sc in reversed(subs)]
 while stk:
  if(op_:=_ops.get(tg:=(it:=stk.pop())[0]))is not None:op_(it)
  elif tg=="SW":
   ck,sw=it[1],it[2];d_,us=sw[4],sw[3]
   while sw[0]>=ck:c_=sw[0];sw[0]-=1;[((nv:=(d_.get(k,0)|1))!=d_.get(k,0)and(us.append((k,d_.get(k,_MISS))),d_.__setitem__(k,nv)))for k in sw[1].get(c_,())];[((nv:=(d_.get(k,0)|2))!=d_.get(k,0)and(us.append((k,d_.get(k,_MISS))),d_.__setitem__(k,nv)))for k in sw[2].get(c_,())]
  elif tg=="CB":nw={_norm_nm(nm,it[3])for nm in _tgt_names(it[1])}-it[2];it[2].update(nw);_ps(nw);_m=_bi_m(it[3]);gl_v=(0 if not(_isa(it[1],_N)and _isa(it[8],(_Tu,ast.List)))else((r_:=0),[r_:=r_|cur_l.get(_m(e_.id),0)for e_ in it[8].elts if _isa(e_,_N)],r_)[2]);gg_v=(0 if not(_isa(it[1],_N)and _isa(it[8],(_Tu,ast.List))and cur_g is not None)else((r_:=0),[r_:=r_|cur_g.get(_m(e_.id),0)for e_ in it[8].elts if _isa(e_,_N)],r_)[2]);[(it[4]and(it[5].append((mk,cur_l.get(mk,_MISS))),(cur_l.__setitem__(mk,gl_v)if(gl_v or fb)else cur_l.pop(mk,None))),it[6]and cur_g is not None and(mk in cur_g or gg_v)and(it[7].append((mk,cur_g.get(mk,_MISS))),(cur_g.__setitem__(mk,gg_v)if gg_v else cur_g.pop(mk,None))))for nm in _tgt_names(it[1])for mk in(_m(nm),)]
  elif tg=="SE":_,expr,ex,lw,io,ci,g_on,psn,cg=it;inner=[];_m=_bi_m(ci);ns_=(inner.append(expr)or())if _isa(expr,_SCOPES)else[expr,*_walk_scope(expr,inner,live=True)];[_emit(k)for n in ns_ if(_isa(n,_N)and _isa(n.ctx,_Ld)and not _in_b(k:=_norm_nm(n.id,ci),ex))or(lw and _isa(n,ast.NamedExpr)and _isa(n.target,_N)and not _in_b(k:=_norm_nm(n.target.id,ci),ex))];(not _isa(expr,_SCOPES)and any(_isa(n,_Ca)for n in ns_)and((io and _bi_run([ast.Expr(expr)],cur_l,chk_dyn=True,mi=_m,gn=("locals","vars","globals")if g_bi else("locals","vars"),fb=fb,bud=bud)[0]and(dyn_l:=True)),(cg and g_on and cur_g is not None and _bi_run([ast.Expr(expr)],cur_g,chk_dyn=True,mi=_m,gn=("globals",),bud=bud)[0]and(dyn_l:=True))));stk.extend(("SS",ch,ex,io,ci,g_on,psn)for ch in reversed(inner))
  elif tg=="CG":_,sc,ix,comp_b,ex,io,ci,g_on,psn,ul,ug=it;cl_=(("P",comp_b),("BU",cur_l,ul),*((("BU",cur_g,ug),)if cur_g is not None else()));(stk.extend((*cl_,*(("SE",e,None,True,io,ci,g_on,psn,True)for e in reversed((sc.key,sc.value)if _isa(sc,ast.DictComp)else(sc.elt,)))))if ix==len(sc.generators)else((g:=sc.generators[ix]),(stk.extend((*cl_,("SE",g.iter,ex if ix==0 else None,True,io,ci,g_on,psn,True)))if _parg._is_empty_iter(g.iter)else((fi:=next((j for j,ife in enumerate(g.ifs)if _parg._const_bool(ife)is False),None)),(stk.extend((*cl_,*(("SE",ife,None,True,io,ci,g_on,psn,True)for ife in reversed(g.ifs[:fi+1])),("CB",g.target,comp_b,ci,io,ul,g_on,ug,g.iter),("SE",g.target,None,True,io,ci,g_on,psn,True),("SE",g.iter,ex if ix==0 else None,True,io,ci,g_on,psn,True)))if fi is not None else(stk.append(("CG",sc,ix+1,comp_b,ex,io,ci,g_on,psn,ul,ug)),stk.extend(("SE",ife,None,True,io,ci,g_on,psn,True)for ife in reversed(g.ifs)),stk.extend((("CB",g.target,comp_b,ci,io,ul,g_on,ug,g.iter),("SE",g.target,None,True,io,ci,g_on,psn,True),("SE",g.iter,ex if ix==0 else None,True,io,ci,g_on,psn,True)))))))))
  elif tg=="CS":_,st,cls_b,cls_gn,ci_in,cls_ta,g_on,csn=it;(((ts:=st.targets if _isa(st,_As)else[st.target]),(_isa(st,_AA)and not fut_ann and stk.append(("SE",st.annotation,cls_b,False,False,ci_in,g_on,csn,False))),(not _isa(st,ast.AugAssign)and _ga(st,"value",None)is not None and stk.append(("CD",ts,cls_b,cls_gn,ci_in))),stk.extend(("SE",t,cls_b,False,False,ci_in,g_on,csn,False)for t in reversed(ts)),(_ga(st,"value",None)is not None and stk.append(("SE",st.value,cls_b,False,False,ci_in,g_on,csn,False))))if _isa(st,(_As,_AA,ast.AugAssign))else((stk.append(("CR",st.targets,cls_b,ci_in)),stk.extend(("SE",t,cls_b,False,False,ci_in,g_on,csn,False)for t in reversed(st.targets)))if _isa(st,ast.Delete)else((((sn_:=_norm_nm(st.name,ci_in))not in cls_gn and stk.append(("A",cls_b,sn_))),stk.append(("SS",st,cls_b,False,ci_in,g_on,csn)))if _isa(st,(_Fn,_AFn,_Cl))else((((_isa(st.name,_N)and(sn_:=_norm_nm(st.name.id,ci_in))not in cls_gn)and stk.append(("A",cls_b,sn_))),cls_ta.append(st))if(_TA and _isa(st,_TA))else(cls_b.update({_norm_nm(a.asname or a.name.split(".")[0],ci_in)for a in st.names if a.name!="*"}-cls_gn)if _isa(st,(_Im,_IF))else(not _isa(st,(ast.Global,ast.Nonlocal))and stk.extend((("CE",st,cls_b,ci_in),("SE",st,cls_b,False,False,ci_in,g_on,csn,False)))))))))
  elif tg=="SS":
   _,sc,ex,io,ci,g_on,psn=it;_m=_bi_m(ci)
   if _isa(sc,(_COMPS,_Cl))or(_TA and _isa(sc,_TA)):(stk.append(("CG",sc,0,set(),ex,io,ci,g_on,psn,[],[]))if _isa(sc,_COMPS)else(((tps:={_norm_nm(tp.name,ci)for tp in sc.type_params if _isa(_ga(tp,"name",None),str)}),stk.extend((("P",tps),("SE",sc.value,ex,False,False,ci,g_on,psn,True),*(("SE",tp,ex,False,False,ci,g_on,psn,True)for tp in reversed(sc.type_params)),("PS",tps))))if(_TA and _isa(sc,_TA))else((tps:={_norm_nm(tp.name,ci)for tp in _ga(sc,"type_params",())if _isa(_ga(tp,"name",None),str)}),(ci_in:=_mk_cls(sc.name.lstrip("_"))),(cls_gl:={_norm_nm(nm,ci_in)for n in _walk_scope(sc)if _isa(n,ast.Global)for nm in n.names}),(cls_nl:={_norm_nm(nm,ci_in)for n in _walk_scope(sc)if _isa(n,ast.Nonlocal)for nm in n.names}),(cls_gn:=cls_gl|cls_nl),(c_gl:={_bi_m(ci_in)(nm)for n in _walk_scope(sc)if _isa(n,ast.Global)for nm in n.names}),(cls_b:=set()),(cls_ta:=[]),(csn:=psn),(g_on and cur_g is not None and((dh:=_bi_run(sc.body,cur_g,chk_dyn=True,mi=_bi_m(ci_in),gn=("globals",),globs=c_gl,bud=bud,gfb=(g_bi[0],g_bi[1],g_bi[2],psn[id(sc)][0]if(io and id(sc)in psn)else 0,None)if(c_gl and g_bi)else None,ev_an=not fut_ann,fut_ann=fut_ann))[0]and(dyn_l:=True),(csn:=dh[4]))),stk.extend((("P",tps),("CTA",cls_ta,cls_b,ci_in,g_on,csn))),stk.extend(("CS",st,cls_b,cls_gn,ci_in,cls_ta,g_on,csn)for st in reversed(sc.body)),stk.append(("CGN",cls_gl,cls_nl)),stk.extend(("SE",e,ex,io,io,ci,g_on,psn,True)for e in reversed((*sc.bases,*(kw.value for kw in sc.keywords),*_ga(sc,"type_params",())))),stk.append(("PS",tps)),stk.extend(("SE",e,ex,io,io,ci,g_on,psn,True)for e in reversed(sc.decorator_list)))))
   else:
    inner,linner=[],[];bnodes=list(_walk_scope(sc,inner));lnodes=list(_walk_scope(sc,linner,live=True));tps={_norm_nm(tp.name,ci)for tp in _ga(sc,"type_params",())if _isa(_ga(tp,"name",None),str)};ohdrs,ahdrs=(*sc.args.defaults,*(x for x in sc.args.kw_defaults if x is not None),*_ga(sc,"decorator_list",())),(*(a.annotation for a in(*sc.args.posonlyargs,*sc.args.args,*sc.args.kwonlyargs,sc.args.vararg,sc.args.kwarg)if a and a.annotation),*((sc.returns,)if _ga(sc,"returns",None)else()));oids,aids={id(n)for e in ohdrs for n in _wsh(e)},{id(n)for e in ahdrs for n in _wsh(e)};tids={id(n)for e in _ga(sc,"type_params",())for n in _wsh(e)}|(set()if fut_ann else aids);hids=oids|tids|aids;g_gl0={_norm_nm(nm,ci)for n in bnodes if id(n)not in hids and _isa(n,ast.Global)for nm in n.names};g_nl0={_norm_nm(nm,ci)for n in bnodes if id(n)not in hids and _isa(n,ast.Nonlocal)for nm in n.names};gn=g_gl0|g_nl0;pns={_norm_nm(nm,ci)for nm in _fn_param_names(sc.args)};locs=({_norm_nm(n.id,ci)for n in bnodes if id(n)not in hids and _isa(n,_N)and _isa(n.ctx,_St)}|pns|{_norm_nm(nm,ci)for n in bnodes if id(n)not in hids and _isa(n,_BIND_N)and _isa((nm:=_bind_nm(n)),str)}|{_norm_nm(a.asname or a.name.split(".")[0],ci)for n in bnodes if id(n)not in hids and _isa(n,(_Im,_IF))for a in n.names if a.name!="*"}|{_norm_nm(ch.name,ci)for ch in inner if id(ch)not in hids and _isa(ch,(_Fn,_AFn,_Cl))}|{_norm_nm(ch.name.id,ci)for ch in inner if id(ch)not in hids and _TA and _isa(ch,_TA)and _isa(ch.name,_N)}|tps)-gn;bch=[ch for ch in linner if id(ch)not in hids];g_res=None
    if g_on and cur_g is not None and(bch or any(id(n)not in hids and _isa(n,_Ca)for n in lnodes)):g_gl={_m(nm)for n in bnodes if id(n)not in hids and _isa(n,ast.Global)for nm in n.names};g_gn=g_gl|{_m(nm)for n in bnodes if id(n)not in hids and _isa(n,ast.Nonlocal)for nm in n.names};g_locs=({_m(n.id)for n in bnodes if id(n)not in hids and _isa(n,_N)and _isa(n.ctx,_St)}|{_m(nm)for nm in _fn_param_names(sc.args)}|{_m(nm)for n in bnodes if id(n)not in hids and _isa(n,_BIND_N)and _isa((nm:=_bind_nm(n)),str)}|{_m(a.asname or a.name.split(".")[0])for n in bnodes if id(n)not in hids and _isa(n,(_Im,_IF))for a in n.names if a.name!="*"}|{_m(ch.name)for ch in inner if id(ch)not in hids and _isa(ch,(_Fn,_AFn,_Cl))}|{_m(ch.name.id)for ch in inner if id(ch)not in hids and _TA and _isa(ch,_TA)and _isa(ch.name,_N)})-g_gn;dmap=psn[id(sc)][1]if id(sc)in psn else None;gh,*g_tail=_bi_run(sc.body if _isa(sc.body,list)else[ast.Expr(sc.body)],cur_g,chk_dyn=True,mi=_m,gn=("globals",),locs=g_locs,dmap=dmap,globs=g_gl,bud=bud,gfb=(g_bi[0],g_bi[1],g_bi[2],psn[id(sc)][0]if(io and id(sc)in psn)else 0,None)if(g_gl and g_bi)else None,ev_an=False,fut_ann=fut_ann);(gh and(dyn_l:=True));g_res=tuple(g_tail)
    (g_bi and[_emit(nm)for nm in g_gl0]);[_emit(nm)for nm in g_nl0 if not _in_b(nm)];[_emit(k)for n in lnodes if id(n)in oids and((_isa(n,_N)and _isa(n.ctx,_Ld)and not _in_b(k:=_norm_nm(n.id,ci),ex))or(_isa(n,ast.NamedExpr)and _isa(n.target,_N)and not _in_b(k:=_norm_nm(n.target.id,ci),ex)))];stk.append(("P",locs));(bch and(_push_sw(bch,g_res,cur_g,None,False,ci,True)if g_res else stk.extend(("SS",ch,None,False,ci,False,{})for ch in reversed(bch))));stk.extend((("FB",lnodes,hids,locs,ci),("P",tps),*(("SS",ch,ex,io,ci,g_on,psn)for ch in reversed(linner)if id(ch)in tids),("FT",lnodes,tids,tps,ex,ci),*(("SS",ch,ex,io,ci,g_on,psn)for ch in reversed(linner)if id(ch)in oids)))
 return out,priv,dyn_l
def _match_priv_trie(fpriv,cls_n,targets):
 out,pt,rt,by_c=set(),{},{},[];u_cls=pt if cls_n else None;(cls_n and cls_n in fpriv and out.update("\x00"+t for t in fpriv[cls_n]))
 for cid,(cn_,ps_)in enumerate(fpriv.items()):by_c.append(ps_);u_=pt;[u_:=u_.setdefault(ch_,{})for ch_ in cn_];u_[""]=cid;[(r_:=rt,[r_:=r_.setdefault(ch_,{})for ch_ in reversed(tl_)],r_.setdefault("",set()).add(cid))for tl_ in ps_]
 for idx_c,ch_ in(enumerate(cls_n,1)if cls_n else()):
  if(u_cls:=u_cls.get(ch_))is None:break
  ("" in u_cls and idx_c<len(cls_n)and((ml_:=len(cls_n)-idx_c),out.update("\x00"+tl_[ml_:]for tl_ in by_c[u_cls[""]]if len(tl_)>ml_+2 and tl_[ml_:ml_+2]=="__" and all(tl_[i_]==cls_n[idx_c+i_]for i_ in range(ml_)))))
 for v_ in targets:
  if not((len(v_)>=4 and v_[0]=="\x00" and u_cls is not None and not v_.endswith("__"))or(len(v_)>=5 and v_[0]=="_" and not v_.endswith("__"))):continue
  u_,fh,lo_k=(u_cls if v_[0]=="\x00" else pt),{},(0 if v_[0]=="\x00" else 1)
  for j_ in range(1,len(v_)):
   if(u_:=u_.get(v_[j_]))is None:break
   ("" in u_ and fh.__setitem__(j_+1,u_[""]))
  for k_ in(range(len(v_)-1,lo_k,-1)if(r_:=rt if fh else None)is not None else()):
   if(r_:=r_.get(v_[k_]))is None:break
   if "" in r_ and(cid:=fh.get(k_))is not None and cid in r_[""]:out.add(v_);break
 return out
def _scan_python_ast(rel,text,*,raw_bytes=None,is_test,soft_lines,max_lines,repo_stems,sec_lines=None):
 conf,susp,imps,tfs,lines,plns=[],[],[],[],text.splitlines(),_sc._phys_split(text)[0];n_lines,isnap,(eff_idx,eff_bc)=len(lines),bool(set(Path(rel).parts[:-1])&_SNAPSHOT_DIRS),((_sc.line_index(text),{})if len(lines)!=len(plns)else(None,None));_sp_pos=(lambda ln,col=0,*,ch=False:_sc.phys_pos_to_sp(text,ln,col,phys_lines=plns,idx=eff_idx,bcache=eff_bc,is_char_col=ch))if eff_idx is not None else(lambda ln,col=0,*,ch=False:ln);(not is_test and((n_lines>max_lines and conf.append(_f("FILE-OVER-MAX-LINES",rel,1,f"{n_lines} lines exceeds hard ceiling {max_lines}")))or(n_lines>soft_lines and susp.append(_f("FILE-BLOAT-HOTSPOT",rel,1,f"{n_lines} lines exceeds recommended {soft_lines}-line target")))))
 try:
  with warnings.catch_warnings():warnings.simplefilter("ignore",SyntaxWarning);tree=ast.parse(raw_bytes if raw_bytes else text,filename=rel);compile(tree,rel,"exec",dont_inherit=True)
 except SyntaxError as exc:conf.append(_f("PYTHON-SYNTAX-ERROR",rel,_sp_pos(int(exc.lineno or 1),max(0,int(exc.offset or 1)-1),ch=True),f"SyntaxError: {_sc.scrub_secrets(str(exc.msg))[0]}"));return conf,susp,imps,tfs,False,None
 except(RecursionError,ValueError,MemoryError,UnicodeError,LookupError)as exc:return conf,susp,imps,tfs,False,f"{rel}: AST parse skipped ({type(exc).__name__})"
 fut_ann=any(_isa(s,_IF)and s.module=="__future__" and s.level==0 and any(a.name=="annotations" for a in s.names)for s in tree.body);mod_bud,mod_bi_e=[False],{"locals":1,"vars":1};_,mod_ed,mod_lf,mod_lm,mod_sn=_bi_run(tree.body,mod_bi_e,gn=("locals","vars"),bud=mod_bud,ev_an=not fut_ann,fut_ann=fut_ann);[mod_bi_e.__setitem__(k,v)if v else mod_bi_e.pop(k,None)for k,v in mod_ed.items()];tfs=[(nd.name,_sp_pos(nd.lineno,nd.col_offset),len(nd.args.args)+len(nd.args.kwonlyargs),_fn_structural_tokens(nd))for nd in tree.body if _isa(nd,(_Fn,_AFn))and not is_test and not isnap and not nd.name.startswith("_")and nd.name not in _GENERIC_FN_NAMES and((_ga(nd,"end_lineno",nd.lineno)or nd.lineno)-nd.lineno)>=6]
 rp=Path(rel);pkg_p=rp.parts[:-1];self_c=".".join(pkg_p)if rp.stem=="__init__" else ".".join((*pkg_p,rp.stem));mt,is_leg=(repo_stems if _isa(repo_stems,dict)else repo_stems[0],False)if _isa(repo_stems,(dict,tuple))else({},True);(is_leg and[(u_:=mt,[u_:=u_.setdefault(p_,{})for p_ in(p for p in s_.split(".")if p)],u_.__setitem__("",""))for s_ in repo_stems]);anc_u,anc_b,anc_d,bk_,bf_,u_p=[mt],[(0,None)],[None]*(len(pkg_p)+1),0,None,mt;[(u_p:=u_p.get(p_)if u_p is not None else None,anc_u.append(u_p),((bk_:=idx_),(bf_:=u_p[""]))if(u_p is not None and "" in u_p)else None,anc_b.append((bk_,bf_)))for idx_,p_ in enumerate(pkg_p,1)];sib,_anc_s,_ok_hit=((anc_u[-1].get("\x00")or{})if(anc_u[-1]is not None and not is_leg)else{}),(lambda k:"" if k<=0 else(anc_d[k]if anc_d[k]is not None else(anc_d.__setitem__(k,".".join(pkg_p[:k]))or anc_d[k]))),(lambda m_,f_:(None if(f_==rel if f_ is not None else(m_==self_c or(is_leg and m_==rp.stem)))else m_))
 def _walk_from(u0,d0,b0,ps_):
  u_,bk,bf=u0,b0[0],b0[1]
  for idx_,p_ in enumerate(ps_,1):
   if u_ is None or(u_:=u_.get(p_))is None:return None,bk,bf
   ("" in u_ and((bk:=d0+idx_),(bf:=u_[""])))
  return u_,bk,bf
 def _emit_if(u_,bk,bf,d0,mps,sib_fb,names):nb,bd=False,None;[((sk_:=(id(ch_),a.name))not in seen_sub and(seen_sub.add(sk_),bd is None and(bd:=f"{p0}.{'.'.join(mps)}" if((p0:=_anc_s(d0))and mps)else(p0 or ".".join(mps))),(m:=_ok_hit(f"{bd}.{a.name}" if bd else a.name,ch_[""]or None))and imps.append(m)))if(a.name!="*" and u_ is not None and(ch_:=u_.get(a.name))is not None and "" in ch_)else(nb:=True)for a in names];((nb and bk and(bk_k:=(("R",bk)if bk<=d0 else("M",d0,tuple(mps[:bk-d0]))))not in seen_best and(seen_best.add(bk_k),(m:=_ok_hit(_anc_s(bk)if bk<=d0 else(f"{p0}.{'.'.join(mps[:bk-d0])}" if(p0:=_anc_s(d0))else ".".join(mps[:bk-d0])),bf or None))and imps.append(m)))or(nb and not bk and sib_fb is not None and("S",mps[0])not in seen_best and(seen_best.add(("S",mps[0])),(m:=_ok_hit(sib_fb[0],sib_fb[1]))and imps.append(m))))
 rel_c,abs_c,imp_s,seen_sub,seen_best,fns,fn_cls,ex_sh,st_c={},{},set(),set(),set(),[],{},set(),[(tree,None,0,None)]
 while st_c:
  nd_,ci_,tc_,enc_=st_c.pop();(id(nd_)in mod_sn and(tc_:=mod_sn[id(nd_)][0]))
  if(s_:=((nd_.id,)if(_isa(nd_,_N)and _isa(nd_.ctx,(_St,ast.Del)))else((nd_.arg,)if _isa(nd_,ast.arg)else((nd_.name,)if _isa(nd_,(_Fn,_AFn,_Cl))else((("@errno" if(a.name=="errno" and a.asname is None)else(a.asname or a.name.split(".")[0]))for a in nd_.names)if _isa(nd_,_Im)else((("*" if a.name=="*" else(a.asname or a.name))for a in nd_.names)if _isa(nd_,_IF)else(((bn_,)if _isa(bn_:=_bind_nm(nd_),str)else())if _isa(nd_,_EX_BIND)else()))))))):[ex_sh.add(x_)for x_ in s_ if x_ in("*","errno","@errno")or x_ in _parg._BI_EXC]
  if _isa(nd_,(_Fn,_AFn,_Cl)):(not _isa(nd_,_Cl)and fns.append(nd_));fn_cls[id(nd_)]=(ci_,tc_,mod_sn[id(nd_)][1]if id(nd_)in mod_sn else None,enc_)
  if _isa(nd_,_Im):[(imp_s.add(a.name),(ps_:=[p for p in a.name.split(".")if p]),(t_:=_walk_from(mt,0,(0,None),ps_)),(bk:=t_[1]),(bf:=t_[2]),((bk and(bk_k:=("M",0,tuple(ps_[:bk])))not in seen_best and(seen_best.add(bk_k),(m:=_ok_hit(".".join(ps_[:bk]),bf or None))and imps.append(m)))or(not bk and sib and ps_ and("S",ps_[0])not in seen_best and(sf_:=sib.get(ps_[0]))is not None and(seen_best.add(("S",ps_[0])),(m:=_ok_hit(sf_[0],sf_[1]))and imps.append(m)))))for a in nd_.names if a.name not in imp_s]
  elif _isa(nd_,_IF)and nd_.level and nd_.level-1<=len(pkg_p):((rk:=(nd_.level,nd_.module))not in rel_c and((d0:=len(pkg_p)-(nd_.level-1)),(mps:=tuple(p for p in nd_.module.split(".")if p)if nd_.module else()),(t_:=_walk_from(anc_u[d0],d0,anc_b[d0],mps)),(is_leg and t_[0]is None and not t_[1]and((d0:=0),(t_:=_walk_from(mt,0,(0,None),mps)if mps else(mt,0,None)))),rel_c.__setitem__(rk,(*t_,d0,mps))));_emit_if(*rel_c[rk],None,nd_.names)
  elif _isa(nd_,_IF)and not nd_.level and nd_.module:((mk:=nd_.module)not in abs_c and((mps:=tuple(p for p in mk.split(".")if p)),(t_:=_walk_from(mt,0,(0,None),mps)),abs_c.__setitem__(mk,(*t_,0,mps,sib.get(mps[0])if(not t_[1]and sib and mps)else None))));_emit_if(*abs_c[mk],nd_.names)
  elif _isa(nd_,ast.ExceptHandler)and not is_test and _is_broad_exc(nd_.type)and len(nd_.body)==1 and(_isa(nd_.body[0],ast.Pass)or(_isa(nd_.body[0],ast.Expr)and _isa(nd_.body[0].value,_Co))):susp.append(_f("SWALLOWED-EXCEPT",rel,_sp_pos(nd_.lineno,nd_.col_offset),"Broad `except: pass` silently discards failures; narrow exception type or surface a warning"))
  nc_,nenc=((_mk_cls(cn_)if(cn_:=nd_.name.lstrip("_"))else None)if _isa(nd_,_Cl)else ci_),(nd_ if _isa(nd_,(_Fn,_AFn,_Cl))else enc_);st_c.extend((ch,nc_,tc_,nenc)for ch in _ic(nd_))
 eff_sec=_sc.secret_lines_in_text(text,is_test=False)if sec_lines is None else sec_lines;ln_idx,sec_sorted,arg_nts=(eff_idx or _sc.line_index(text),sorted(eff_sec),[])if eff_sec else(eff_idx,None,[]);(not is_test and conf.extend(_parg.scan_unused_argparse(rel,text,[*fns,*([ast.FunctionDef(name="<module>",args=ast.arguments(posonlyargs=[],args=[],kwonlyargs=[],kw_defaults=[],defaults=[]),body=tree.body,decorator_list=[])]if tree.body else[])],(mod_bi_e,mod_lf,mod_lm),(mod_bud[0],fut_ann),eff_sec,ln_idx,sec_sorted,_sp_pos,(_walk_scope,_tgt_names,_bi_run,_nested_free,fn_cls,_match_priv_trie,_reach_ids,ex_sh,_resolve_fn_bi),notes=arg_nts)))
 for fn in(fns if any(h in rel.lower()for h in _PARITY_FILE_HINTS)else()):
  if not any(k in(low_fn:=fn.name.lower())for k in("parity","causal","blind","grad","backward")):continue
  ("causal" in low_fn and re.search(r"\.sum\(\)\s*(?:\.\s*backward\(|\n[\s\S]{0,120}\.backward\()",seg:="".join(plns[fn.lineno-1:_ga(fn,"end_lineno",fn.lineno)]))and "randn" not in seg and susp.append(_f("CAUSAL-UNWEIGHTED-SUM",rel,_sp_pos(fn.lineno,fn.col_offset),f"`{_disp_id(fn.name)}()` uses unweighted `.sum()` before `.backward()`; signed leaks [a, -a] can cancel to 0")))
  if "parity" in low_fn:
   rg_c,has_and_rg,has_cmp_rg,po_st={},False,False,[(fn,False)]
   while po_st:
    nd,seen=po_st.pop()
    ((po_st.append((nd,True)),po_st.extend((c,False)for c in _ic(nd)))if not seen else(rg_c.__setitem__(id(nd),1 if(_isa(nd,_At)and nd.attr=="requires_grad")else sum(rg_c.get(id(c),0)for c in _ic(nd))),(_isa(nd,ast.Compare)and any(_isa(o,(ast.Eq,ast.NotEq))for o in nd.ops)and sum(rg_c.get(id(p),0)>0 for p in(nd.left,*nd.comparators))>=2 and(has_cmp_rg:=True)),(_isa(nd,ast.If)and _isa(nd.test,ast.BoolOp)and _isa(nd.test.op,ast.And)and sum(rg_c.get(id(v),0)>0 for v in nd.test.values)>=2 and(has_and_rg:=True))))
   (has_and_rg and not has_cmp_rg and susp.append(_f("PARITY-SILENT-DETACH-SKIP",rel,_sp_pos(fn.lineno,fn.col_offset),f"`{_disp_id(fn.name)}()` gates backward parity on `both requires_grad` without mismatch rejection; a detached candidate can silently pass")))
 return conf,susp,sorted(set(imps)),tfs,True,("; ".join(arg_nts[:8])+(f" (+{len(arg_nts)-8} more)" if len(arg_nts)>8 else "")if arg_nts else None)
