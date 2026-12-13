"""Python AST static risk analyzer for whole-repo audit (stdlib only; companion to rds_repo_audit)."""
from __future__ import annotations
import ast,re,sys,warnings
from pathlib import Path;sys.dont_write_bytecode=True
if(_HERE:=str(Path(__file__).resolve().parent))not in sys.path:sys.path.insert(0,_HERE)
import rds_repo_pyarg as _parg,rds_repo_scrub as _sc
_SNAPSHOT_DIRS,_PARITY_FILE_HINTS=frozenset({"experiments","archive","archives","backup","backups","vendor","third_party"}),("guard","parity","causal","eval","verify","check","gate","audit")
_GENERIC_FN_NAMES=frozenset({"main","run","cli","setup","load","save","parse","check","status","format","render","build","init","clean","reset","help","version","get","set","read","write","update","delete","list","show","export"})
_COMPS,_SCOPES,_BIND_N,_TA,_N,_At,_As,_AA,_Ca,_Co,_Ld,_St,_Fn,_AFn,_Cl,_Tu=_parg._COMPS,_parg._SCOPES,_parg._BIND_N,_parg._TA,_parg._N,_parg._At,_parg._As,_parg._AA,_parg._Ca,_parg._Co,_parg._Ld,_parg._St,_parg._Fn,_parg._AFn,_parg._Cl,_parg._Tu
_Im,_IF,_ic,_ga,_isa,_has_real_secret,_f,_disp_id,_bind_nm,_fn_param_names=ast.Import,ast.ImportFrom,ast.iter_child_nodes,getattr,isinstance,_sc.has_secret_raw,_parg._f,_parg._disp_id,_parg._bind_nm,_parg._fn_param_names
_EX_BIND=(*_BIND_N,_ga(ast,"TypeVar",()),_ga(ast,"ParamSpec",()),_ga(ast,"TypeVarTuple",()))
_fn_structural_tokens=lambda node:frozenset(f"{type(n).__name__}:{_ga(n,'attr','')}" for n in ast.walk(node))
_is_broad_exc=lambda e:e is None or(_isa(e,_N)and e.id in("Exception","BaseException"))or(_isa(e,_Tu)and any(_isa(x,_N)and x.id in("Exception","BaseException")for x in e.elts))
def _walk_scope(root,nested=None):
 stk=list(reversed(list(_ic(root))))
 while stk:
  if _isa(nd:=stk.pop(),_SCOPES):(nested.append(nd)if nested is not None else None);continue
  yield nd;stk.extend(reversed(list(_ic(nd))))
def _tgt_names(t):
 out,st=set(),[t]
 while st:(out.add(x.id)if _isa(x:=st.pop(),_N)else(st.extend(x.elts if not _isa(x,ast.Starred)else(x.value,))if _isa(x,(_Tu,ast.List,ast.Starred))else None))
 return out
_mk_cls,_norm_nm=(lambda cn,um=None,uf=None:(cn,f"_{cn}",len(cn)+1,um,uf)if cn else None),(lambda nm,ci:nm if not ci else((ci[0],nm)if(nm.startswith("__")and not nm.endswith("__"))else((ci[0],nm[ci[2]:])if(len(nm)>ci[2]+2 and nm.startswith(ci[1])and nm[ci[2]:ci[2]+2]=="__" and not nm.endswith("__"))else nm)))
def _mk_bi_tr(names):
 tr={}
 for k in names:
  if k.startswith("_"):u=tr;[u:=u.setdefault(c,{})for c in k];u[""]=True
 return tr
def _walk_tr(tr,s):
 u=tr
 for c in s:
  if(u:=u.get(c))is None:return None
 return u
_bi_in,_bi_add,_bi_del= (lambda nm,s:(nm in s[1])or((nm not in s[2])and((((u:=_walk_tr(s[3],nm[1:]))is not None and "" in u)if s[3]else False)if(len(s) >3 and nm.startswith("\x00"))else(nm in s[0])))),(lambda nm,s,ev:(s[1].add(nm),s[2].discard(nm),ev.add(nm))),(lambda nm,s:(s[1].discard(nm),s[2].add(nm)))
def _reach_ids(stmts):
 rids,r_bsk,_cb,_wp,_ir=set(),[],_parg._const_bool,_parg._w_pure,_parg._is_irref
 def _r(ss):
  for st in ss:
   rids.add(id(st))
   if _isa(st,(ast.Return,ast.Raise)):return 1 if _isa(st,ast.Return)else 2
   if _isa(st,ast.Break):(r_bsk and _parg._put(r_bsk[-1],0,True));return 3
   if _isa(st,ast.Continue):return 4
   if _isa(st,ast.If):
    cur,hel,ek=st,False,1
    while True:
     rids.add(id(cur));tv=_cb(cur.test)
     if tv is not False:
      ex=_r(cur.body);ek= (max(ek,ex)if ek else 0)if ex else 0
      if tv is True:hel=True;break
     if len(cur.orelse) ==1 and _isa(cur.orelse[0],ast.If):cur=cur.orelse[0]
     else:hel,ex2=bool(cur.orelse),(_r(cur.orelse)if cur.orelse else 0);ek= (max(ek,ex2)if ek else 0)if ex2 else 0;break
    if hel and ek:return ek
   elif _isa(st,(ast.With,ast.AsyncWith))and(ex_w:=_r(st.body))in(1,3,4)and _wp(st):return ex_w
   elif _isa(st,_parg._TRY_ST):
    sb= [False]if st.finalbody else None;(r_bsk.append(sb)if sb is not None else None);ex_b=_r(st.body);ek=_r(st.orelse)if(not ex_b and st.orelse)else ex_b
    for h in st.handlers:rids.add(id(h));ex_h=_r(h.body);ek= (max(ek,ex_h)if ek else 0)if ex_h else 0
    (r_bsk.pop()if sb is not None else None);ex_f=_r(st.finalbody)if st.finalbody else 0
    if sb is not None and ex_f==0 and sb[0]and r_bsk:r_bsk[-1][0] =True
    if ex_f or ek:return ex_f or ek
   elif _parg._MATCH_ST and _isa(st,_parg._MATCH_ST):
    hir,ek=False,1
    for cs in st.cases:
     rids.add(id(cs));gtv=(_cb(cs.guard)if cs.guard is not None else True)
     if gtv is not False:ex_c=_r(cs.body);ek=(max(ek,ex_c)if ek else 0)if ex_c else 0
     if _parg._is_irref_p(cs.pattern)and gtv is True:hir=True;break
    if hir and ek:return ek
   elif _isa(st,_parg._LOOP_ST):
    if(wtv:=(_cb(st.test)if _isa(st,_parg._Wh)else(False if(_isa(st,ast.For)and _parg._is_empty_iter(st.iter))else None)))is False:
     if st.orelse and(ex_o:=_r(st.orelse)):return ex_o
     continue
    lb=[False];r_bsk.append(lb);ex_l=_r(st.body);r_bsk.pop()
    if wtv is True and not lb[0]:return ex_l if ex_l in(1,2)else 2
    elif wtv is not True and st.orelse and(ex_o:=_r(st.orelse))and not lb[0]:return ex_o
  return 0
 _r(stmts);return rids
def _bi_expr_k(e,bm,bf,_m,gn):
 k,q=0,[(e,0)]
 while q:
  u,md=q.pop()
  if _isa(u,_N):k|=(1 if _bi_in(_m(u.id),bm)else 0)if md else((1 if _bi_in(_m(u.id),bf)else 0)|(2 if _bi_in(_m(u.id),bm)else 0))
  elif not md and _isa(u,_At)and u.attr in gn:q.append((u.value,1))
  elif _isa(u,ast.NamedExpr):q.append((u.value,md))
  elif _isa(u,ast.IfExp):q.extend(((u.body,md),(u.orelse,md))if(tv:=_parg._const_bool(u.test))is None else(((u.body,md),)if tv else((u.orelse,md),)))
  elif _isa(u,ast.BoolOp):
   if _isa(u.op,ast.And):
    if all(_parg._const_bool(v)is not False for v in u.values[:-1]):q.append((u.values[-1],md))
   else:
    for v in u.values:
     if(cv:=_parg._const_bool(v))is not False:q.append((v,md))
     if cv is True:break
 return k
def _collect_bi(nodes,bm,bf,*,chk_dyn=False,mi=None,gn=("locals","vars"),top_ids=None):
 hit,add_m,add_f,_m=False,set(),set(),(mi or(lambda a:a))
 for n in nodes:
  if chk_dyn and _is_dyn_loc(n,bm,bf,_m,gn):hit=True
  can_del=(top_ids is None or id(n)in top_ids)
  if _isa(n,_Im):[_bi_add(nm,bm,add_m)if a.name=="builtins" else(can_del and(_bi_del(nm,bm),_bi_del(nm,bf)))for a in n.names for nm in(_m(a.asname or a.name.split(".")[0]),)]
  elif _isa(n,_IF):[(_bi_add(nm,bf,add_f)if(n.module=="builtins" and n.level==0 and a.name in gn)else(can_del and(_bi_del(nm,bm),_bi_del(nm,bf))))for a in n.names if a.name!="*" for nm in(_m(a.asname or a.name),)]
  elif _isa(n,(_Fn,_AFn,_Cl)):mn=_m(n.name);(can_del and(_bi_del(mn,bm),_bi_del(mn,bf)))
  elif _isa(n,ast.NamedExpr)and _isa(n.target,_N):ek,tn=_bi_expr_k(n.value,bm,bf,_m,gn),_m(n.target.id);((ek&1)and _bi_add(tn,bf,add_f));((ek&2)and _bi_add(tn,bm,add_m))
  elif _isa(n,(_As,_AA))and n.value is not None:
   ts,v=(n.targets if _isa(n,_As)else[n.target]),n.value
   if chk_dyn and any(_is_dyn_loc(x,bm,bf,_m,gn)for x in(v,*_walk_scope(v))):hit=True
   ek=_bi_expr_k(v,bm,bf,_m,gn);[(((_bi_add(tn,bf,add_f)if(ek&1)else(can_del and _bi_del(tn,bf))),(_bi_add(tn,bm,add_m)if(ek&2)else(can_del and _bi_del(tn,bm))))if(_isa(t,_N)and(tn:=_m(t.id))is not None)else[(can_del and(_bi_del(_m(nm),bm),_bi_del(_m(nm),bf)))for nm in _tgt_names(t)])for t in ts]
 return(hit or(chk_dyn and bool(bm[1]or bf[1])and any(_is_dyn_loc(n,(set(),bm[1],set()),(set(),bf[1],set()),_m,gn)for n in nodes))),add_m,add_f
_is_dyn_loc=lambda n,bm,bf,_m=(lambda a:a),gn=("locals","vars"):_isa(n,_Ca)and not n.args and not n.keywords and bool(_bi_expr_k(n.func,bm,bf,_m,gn)&1)
def _nested_free(subs,bm,bf,cls_info=None,gbf=None):
 out,priv,dyn_l,bc=set(),{},False,{};_in_b,_ps,_pp,_emit,_wsh=(lambda nm,ex=None:(nm in bc)or(ex is not None and nm in ex)),(lambda s:[bc.__setitem__(k,bc.get(k,0)+1)for k in s]),(lambda s:[bc.pop(k)if bc[k]==1 else bc.__setitem__(k,bc[k]-1)for k in s]),(lambda k:(priv.setdefault(k[0],set()).add(k[1])if _isa(k,tuple)else out.add(k))),(lambda e:(e,)if _isa(e,_SCOPES)else(e,*_walk_scope(e,hi_:=[]),*hi_))
 _mn_id=lambda ci:(lambda a:("\x00"+a)if(a.startswith("__")and not a.endswith("__"))else(("\x00"+a[ci[2]:])if(len(a)>ci[2]+2 and a.startswith(ci[1])and a[ci[2]:ci[2]+2]=="__" and not a.endswith("__"))else a))if ci else(lambda a:a)
 stk=[("SS",sc,None,True,cls_info,gbf)for sc in reversed(subs)]
 while stk:
  it=stk.pop();tg=it[0]
  if tg=="P":_pp(it[1])
  elif tg=="PS":_ps(it[1])
  elif tg=="A":it[1].add(it[2])
  elif tg=="CGN":[_emit(nm)for nm in it[1]if not _in_b(nm)]
  elif tg=="CB":nw={_norm_nm(nm,it[3])for nm in _tgt_names(it[1])}-it[2];it[2].update(nw);_ps(nw)
  elif tg=="CD":[it[2].update({_norm_nm(nm,it[4])for nm in _tgt_names(t)}-it[3])for t in it[1]]
  elif tg=="CR":[it[2].difference_update(_norm_nm(nm,it[3])for nm in _tgt_names(t))for t in it[1]]
  elif tg=="CE":[it[2].difference_update(_norm_nm(nm,it[3])for nm in _tgt_names(t))for n in _walk_scope(it[1])if _isa(n,ast.Delete)for t in n.targets]
  elif tg=="FT":_ps(it[3]);[_emit(k)for n in it[1]if id(n)in it[2]and((_isa(n,_N)and _isa(n.ctx,_Ld)and not _in_b(k:=_norm_nm(n.id,it[5]),it[4]))or(_isa(n,ast.NamedExpr)and _isa(n.target,_N)and not _in_b(k:=_norm_nm(n.target.id,it[5]),it[4])))]
  elif tg=="FB":_ps(it[3]);[_emit(k)for n in it[1]if id(n)not in it[2]and _isa(n,_N)and _isa(n.ctx,_Ld)and not _in_b(k:=_norm_nm(n.id,it[4]))]
  elif tg=="SE":_,expr,ex,lw,io,ci,gs_=it;inner=[];_m=_mn_id(ci);gbm,gbf_=((gs_[0],set(),set(),None),(gs_[1],set(),set(),None))if gs_ else(None,None);[((_emit(k)if(_isa(n,_N)and _isa(n.ctx,_Ld)and not _in_b(k:=_norm_nm(n.id,ci),ex))else(_emit(k)if(lw and _isa(n,ast.NamedExpr)and _isa(n.target,_N)and not _in_b(k:=_norm_nm(n.target.id,ci),ex))else None)),(dyn_l:=True)if((io and _is_dyn_loc(n,bm,bf,_m))or(gs_ and _is_dyn_loc(n,gbm,gbf_,_m,("globals",))))else None)for n in((inner.append(expr)or())if _isa(expr,_SCOPES)else[expr,*_walk_scope(expr,inner)])];stk.extend(("SS",ch,ex,io,ci,gs_)for ch in reversed(inner))
  elif tg=="CG":_,sc,ix,comp_b,ex,io,ci,gs_=it;((stk.append(("P",comp_b)),stk.extend(("SE",e,None,True,io,ci,gs_)for e in reversed((sc.key,sc.value)if _isa(sc,ast.DictComp)else(sc.elt,))))if ix==len(sc.generators)else((g:=sc.generators[ix]),stk.append(("CG",sc,ix+1,comp_b,ex,io,ci,gs_)),stk.extend(("SE",ife,None,True,io,ci,gs_)for ife in reversed(g.ifs)),stk.extend((("CB",g.target,comp_b,ci),("SE",g.target,None,True,io,ci,gs_),("SE",g.iter,ex if ix==0 else None,True,io,ci,gs_)))))
  elif tg=="CS":
   _,st,cls_b,cls_gn,ci_in,cls_ta,gs_=it
   if _isa(st,(_As,_AA,ast.AugAssign)):ts=st.targets if _isa(st,_As)else[st.target];(not _isa(st,ast.AugAssign)and _ga(st,"value",None)is not None and stk.append(("CD",ts,cls_b,cls_gn,ci_in)));stk.extend(("SE",t,cls_b,False,False,ci_in,gs_)for t in reversed(ts));(_isa(st,_AA)and stk.append(("SE",st.annotation,cls_b,False,False,ci_in,gs_)));(_ga(st,"value",None)is not None and stk.append(("SE",st.value,cls_b,False,False,ci_in,gs_)))
   elif _isa(st,ast.Delete):stk.append(("CR",st.targets,cls_b,ci_in));stk.extend(("SE",t,cls_b,False,False,ci_in,gs_)for t in reversed(st.targets))
   elif _isa(st,(_Fn,_AFn,_Cl)):((sn_:=_norm_nm(st.name,ci_in))not in cls_gn and stk.append(("A",cls_b,sn_)));stk.append(("SS",st,cls_b,False,ci_in,gs_))
   elif _TA and _isa(st,_TA):((_isa(st.name,_N)and(sn_:=_norm_nm(st.name.id,ci_in))not in cls_gn)and stk.append(("A",cls_b,sn_)));cls_ta.append(st)
   elif _isa(st,(_Im,_IF)):cls_b.update({_norm_nm(a.asname or a.name.split(".")[0],ci_in)for a in st.names if a.name!="*"}-cls_gn)
   elif not _isa(st,(ast.Global,ast.Nonlocal)):stk.extend((("CE",st,cls_b,ci_in),("SE",st,cls_b,False,False,ci_in,gs_)))
  elif tg=="CTA":_,cta,cls_b,ci_in,gs_=it;stk.extend(("SS",st,cls_b,False,ci_in,gs_)for st in reversed(cta))
  elif tg=="SS":
   _,sc,ex,io,ci,gs_=it;_m=_mn_id(ci)
   if _isa(sc,_COMPS):stk.append(("CG",sc,0,set(),ex,io,ci,gs_))
   elif _TA and _isa(sc,_TA):tps={_norm_nm(tp.name,ci)for tp in sc.type_params if _isa(_ga(tp,"name",None),str)};stk.extend((("P",tps),("SE",sc.value,ex,False,False,ci,gs_),*(("SE",tp,ex,False,False,ci,gs_)for tp in reversed(sc.type_params)),("PS",tps)))
   elif _isa(sc,_Cl):tps={_norm_nm(tp.name,ci)for tp in _ga(sc,"type_params",())if _isa(_ga(tp,"name",None),str)};ci_in=_mk_cls(sc.name.lstrip("_"));cls_gn={_norm_nm(nm,ci_in)for n in _walk_scope(sc)if _isa(n,(ast.Global,ast.Nonlocal))for nm in n.names};cls_b,cls_ta=set(),[];stk.extend((("P",tps),("CTA",cls_ta,cls_b,ci_in,gs_)));stk.extend(("CS",st,cls_b,cls_gn,ci_in,cls_ta,gs_)for st in reversed(sc.body));stk.append(("CGN",cls_gn));stk.extend(("SE",e,ex,io,io,ci,gs_)for e in reversed((*sc.bases,*(kw.value for kw in sc.keywords),*_ga(sc,"type_params",()))));stk.append(("PS",tps));stk.extend(("SE",e,ex,io,io,ci,gs_)for e in reversed(sc.decorator_list))
   else:
    inner=[];bnodes=list(_walk_scope(sc,inner));tps={_norm_nm(tp.name,ci)for tp in _ga(sc,"type_params",())if _isa(_ga(tp,"name",None),str)};ohdrs,thdrs=(*sc.args.defaults,*(x for x in sc.args.kw_defaults if x is not None),*_ga(sc,"decorator_list",())),(*_ga(sc,"type_params",()),*(a.annotation for a in(*sc.args.posonlyargs,*sc.args.args,*sc.args.kwonlyargs,sc.args.vararg,sc.args.kwarg)if a and a.annotation),*((sc.returns,)if _ga(sc,"returns",None)else()));oids,tids={id(n)for e in ohdrs for n in _wsh(e)},{id(n)for e in thdrs for n in _wsh(e)};hids=oids|tids
    gn={_norm_nm(nm,ci)for n in bnodes if id(n)not in hids and _isa(n,(ast.Global,ast.Nonlocal))for nm in n.names};pns={_norm_nm(nm,ci)for nm in _fn_param_names(sc.args)};locs=({_norm_nm(n.id,ci)for n in bnodes if id(n)not in hids and _isa(n,_N)and _isa(n.ctx,_St)}|pns|{_norm_nm(nm,ci)for n in bnodes if id(n)not in hids and _isa(n,_BIND_N)and _isa((nm:=_bind_nm(n)),str)}|{_norm_nm(a.asname or a.name.split(".")[0],ci)for n in bnodes if id(n)not in hids and _isa(n,(_Im,_IF))for a in n.names if a.name!="*"}|{_norm_nm(ch.name,ci)for ch in inner if id(ch)not in hids and _isa(ch,(_Fn,_AFn,_Cl))}|{_norm_nm(ch.name.id,ci)for ch in inner if id(ch)not in hids and _TA and _isa(ch,_TA)and _isa(ch.name,_N)}|tps)-gn
    g_in=None
    if gs_:
     dm_,df_,gpns,gmb_,gfb_=set(),set(),{_m(nm)for nm in _fn_param_names(sc.args)},(gs_[0],set(),set(),None),(gs_[1],set(),set(),None);pa_=(*sc.args.posonlyargs,*sc.args.args);d_p=[*((pa_[len(pa_)-len(sc.args.defaults):][i].arg,dv)for i,dv in enumerate(sc.args.defaults)),*((a.arg,dv)for a,dv in zip(sc.args.kwonlyargs,sc.args.kw_defaults)if dv is not None)];d_k=[(_m(pn),_bi_expr_k(dv,gmb_,gfb_,_m,("globals",)))for pn,dv in d_p];gb0,gf0=(gs_[0]-gpns)|{pn for pn,ek in d_k if ek&2},(gs_[1]-gpns)|{pn for pn,ek in d_k if ek&1}
     if any(id(n)in hids and _is_dyn_loc(n,gmb_,gfb_,_m,("globals",))for n in bnodes):dyn_l=True
     gh,gam,gaf=_collect_bi([n for n in bnodes if id(n)not in hids],(gb0,set(),dm_,None),(gf0,set(),df_,None),chk_dyn=True,mi=_m,gn=("globals",),top_ids=({id(s)for s in sc.body}if _isa(sc.body,list)else None));(gh and(dyn_l:=True));g_in=((gb0-dm_)|gam,(gf0-df_)|gaf)
    [_emit(nm)for nm in gn if not _in_b(nm)];(io and any(id(n)in hids and _is_dyn_loc(n,bm,bf,_m)for n in bnodes)and(dyn_l:=True));[_emit(k)for n in bnodes if id(n)in oids and((_isa(n,_N)and _isa(n.ctx,_Ld)and not _in_b(k:=_norm_nm(n.id,ci),ex))or(_isa(n,ast.NamedExpr)and _isa(n.target,_N)and not _in_b(k:=_norm_nm(n.target.id,ci),ex)))]
    stk.append(("P",locs));stk.extend(("SS",ch,None,False,ci,g_in)for ch in reversed(inner)if id(ch)not in hids);stk.append(("FB",bnodes,hids,locs,ci));stk.append(("P",tps));stk.extend(("SS",ch,ex,io,ci,gs_)for ch in reversed(inner)if id(ch)in tids);stk.append(("FT",bnodes,tids,tps,ex,ci));stk.extend(("SS",ch,ex,io,ci,gs_)for ch in reversed(inner)if id(ch)in oids)
 return out,priv,dyn_l
def _match_priv_trie(fpriv,cls_n,targets):
 out,pt,rt,by_c=set(),{},{},[]
 if cls_n and cls_n in fpriv:out.update("\x00"+t for t in fpriv[cls_n])
 for cid,(cn_,ps_)in enumerate(fpriv.items()):
  by_c.append(ps_);u_=pt;[u_:=u_.setdefault(ch_,{})for ch_ in cn_];u_[""] =cid
  for tl_ in ps_:r_=rt;[r_:=r_.setdefault(ch_,{})for ch_ in reversed(tl_)];r_.setdefault("",set()).add(cid)
 u_cls=pt if cls_n else None
 if cls_n:
  for idx_c,ch_ in enumerate(cls_n,1):
   if(u_cls:=u_cls.get(ch_))is None:break
   if "" in u_cls and idx_c<len(cls_n):ml_=len(cls_n) -idx_c;out.update("\x00"+tl_[ml_:]for tl_ in by_c[u_cls[""]]if len(tl_) >ml_+2 and tl_[ml_:ml_+2] =="__" and all(tl_[i_] ==cls_n[idx_c+i_]for i_ in range(ml_)))
 for v_ in targets:
  if(len(v_) >=4 and v_[0] =="\x00" and u_cls is not None and not v_.endswith("__"))or(len(v_) >=5 and v_[0] =="_" and not v_.endswith("__")):
   u_,fh,lo_k= (u_cls if v_[0] =="\x00" else pt),{},(0 if v_[0] =="\x00" else 1)
   for j_ in range(1,len(v_)):
    if(u_:=u_.get(v_[j_]))is None:break
    if "" in u_:fh[j_+1] =u_[""]
   if fh:
    r_=rt
    for k_ in range(len(v_) -1,lo_k,-1):
     if(r_:=r_.get(v_[k_]))is None:break
     if "" in r_ and(cid:=fh.get(k_))is not None and cid in r_[""]:out.add(v_);break
 return out
def _scan_python_ast(rel,text,*,raw_bytes=None,is_test,soft_lines,max_lines,repo_stems,sec_lines=None):
 conf,susp,imps,tfs,lines,plns= [],[],[],[],text.splitlines(),_sc._phys_split(text)[0]
 n_lines,isnap,(eff_idx,eff_bc) =len(lines),bool(set(Path(rel).parts[:-1]) &_SNAPSHOT_DIRS),((_sc.line_index(text),{})if len(lines) !=len(plns)else(None,None))
 _sp_pos= (lambda ln,col=0,*,ch=False:_sc.phys_pos_to_sp(text,ln,col,phys_lines=plns,idx=eff_idx,bcache=eff_bc,is_char_col=ch))if eff_idx is not None else(lambda ln,col=0,*,ch=False:ln)
 if not is_test and n_lines>max_lines:conf.append(_f("FILE-OVER-MAX-LINES",rel,1,f"{n_lines} lines exceeds hard ceiling {max_lines}"))
 elif not is_test and n_lines>soft_lines:susp.append(_f("FILE-BLOAT-HOTSPOT",rel,1,f"{n_lines} lines exceeds recommended {soft_lines}-line target"))
 try:
  with warnings.catch_warnings():warnings.simplefilter("ignore",SyntaxWarning);tree=ast.parse(raw_bytes if raw_bytes else text,filename=rel);compile(tree,rel,"exec",dont_inherit=True)
 except SyntaxError as exc:conf.append(_f("PYTHON-SYNTAX-ERROR",rel,_sp_pos(int(exc.lineno or 1),max(0,int(exc.offset or 1) -1),ch=True),f"SyntaxError: {_sc.scrub_secrets(str(exc.msg))[0]}"));return conf,susp,imps,tfs,False,None
 except(RecursionError,ValueError,MemoryError,UnicodeError,LookupError)as exc:return conf,susp,imps,tfs,False,f"{rel}: AST parse skipped ({type(exc).__name__})"
 mod_bm,mod_bf,md_m,md_f=set(),{"locals","vars"},set(),set();_collect_bi(tree.body,(set(),mod_bm,md_m),(set(),mod_bf,md_f));mod_bm-=md_m;mod_bf-=md_f;bm_tr,bf_tr=_mk_bi_tr(mod_bm),_mk_bi_tr(mod_bf)
 tfs= [(nd.name,_sp_pos(nd.lineno,nd.col_offset),len(nd.args.args) +len(nd.args.kwonlyargs),_fn_structural_tokens(nd))for nd in tree.body if _isa(nd,(_Fn,_AFn))and not is_test and not isnap and not nd.name.startswith("_")and nd.name not in _GENERIC_FN_NAMES and((_ga(nd,"end_lineno",nd.lineno)or nd.lineno) -nd.lineno) >=6]
 rp=Path(rel);pkg_p=rp.parts[:-1];self_c=".".join(pkg_p)if rp.stem=="__init__" else ".".join((*pkg_p,rp.stem))
 mt,is_leg=(repo_stems if _isa(repo_stems,dict)else repo_stems[0],False)if _isa(repo_stems,(dict,tuple))else({},True)
 if is_leg:
  for s_ in repo_stems:u_=mt;[u_:=u_.setdefault(p_,{})for p_ in(p for p in s_.split(".")if p)];u_[""]=""
 anc_u,anc_b,anc_d,bk_,bf_,u_p= [mt],[(0,None)],[None] * (len(pkg_p) +1),0,None,mt
 for idx_,p_ in enumerate(pkg_p,1):u_p=u_p.get(p_)if u_p is not None else None;anc_u.append(u_p);((bk_:=idx_),(bf_:=u_p[""]))if(u_p is not None and "" in u_p)else None;anc_b.append((bk_,bf_))
 sib,_anc_s,_ok_hit= ((anc_u[-1].get("\x00")or{})if(anc_u[-1]is not None and not is_leg)else{}),(lambda k:"" if k<=0 else(anc_d[k]if anc_d[k]is not None else(anc_d.__setitem__(k,".".join(pkg_p[:k]))or anc_d[k]))),(lambda m_,f_:(None if(f_==rel if f_ is not None else(m_==self_c or(is_leg and m_==rp.stem)))else m_))
 def _walk_from(u0,d0,b0,ps_):
  u_,bk,bf=u0,b0[0],b0[1]
  for idx_,p_ in enumerate(ps_,1):
   if u_ is None or(u_:=u_.get(p_))is None:return None,bk,bf
   if "" in u_:bk,bf=d0+idx_,u_[""]
  return u_,bk,bf
 rel_c,abs_c,imp_s,seen_sub,seen_best= {},{},set(),set(),set()
 def _emit_if(u_,bk,bf,d0,mps,sib_fb,names):
  nb,bd=False,None
  for a in names:
   if a.name!="*" and u_ is not None and(ch_:=u_.get(a.name))is not None and "" in ch_:
    if(sk_:= (id(ch_),a.name))not in seen_sub:
     seen_sub.add(sk_);bd= (f"{p0}.{'.'.join(mps)}" if((p0:=_anc_s(d0))and mps)else(p0 or ".".join(mps)))if bd is None else bd
     if m:=_ok_hit(f"{bd}.{a.name}" if bd else a.name,ch_[""]or None):imps.append(m)
   else:nb=True
  if nb and bk and(bk_k:= (("R",bk)if bk<=d0 else("M",d0,tuple(mps[:bk-d0]))))not in seen_best:
   seen_best.add(bk_k)
   if m:=_ok_hit(_anc_s(bk)if bk<=d0 else(f"{p0}.{'.'.join(mps[:bk-d0])}" if(p0:=_anc_s(d0))else ".".join(mps[:bk-d0])),bf or None):imps.append(m)
  elif nb and not bk and sib_fb is not None and("S",mps[0])not in seen_best:
   seen_best.add(("S",mps[0]))
   if m:=_ok_hit(sib_fb[0],sib_fb[1]):imps.append(m)
 fns,fn_cls,ex_sh,st_c=[],{},set(),[(tree,None)]
 while st_c:
  nd_,ci_=st_c.pop()
  if(s_:=((nd_.id,)if(_isa(nd_,_N)and _isa(nd_.ctx,(_St,ast.Del)))else((nd_.arg,)if _isa(nd_,ast.arg)else((nd_.name,)if _isa(nd_,(_Fn,_AFn,_Cl))else((("@errno" if(a.name=="errno" and a.asname is None)else(a.asname or a.name.split(".")[0]))for a in nd_.names)if _isa(nd_,_Im)else((("*" if a.name=="*" else(a.asname or a.name))for a in nd_.names)if _isa(nd_,_IF)else(((bn_,)if _isa(bn_:=_bind_nm(nd_),str)else())if _isa(nd_,_EX_BIND)else()))))))):[ex_sh.add(x_)for x_ in s_ if x_ in("*","errno","@errno")or x_ in _parg._BI_EXC]
  if _isa(nd_,(_Fn,_AFn)):fns.append(nd_);fn_cls[id(nd_)]=ci_
  elif _isa(nd_,_Im):
   for a in nd_.names:
    if a.name in imp_s:continue
    imp_s.add(a.name);ps_=[p for p in a.name.split(".")if p];_,bk,bf=_walk_from(mt,0,(0,None),ps_)
    if bk and(bk_k:=("M",0,tuple(ps_[:bk])))not in seen_best:seen_best.add(bk_k);((imps.append(m))if(m:=_ok_hit(".".join(ps_[:bk]),bf or None))else None)
    elif not bk and sib and ps_ and("S",ps_[0])not in seen_best and(sf_:=sib.get(ps_[0]))is not None:seen_best.add(("S",ps_[0]));((imps.append(m))if(m:=_ok_hit(sf_[0],sf_[1]))else None)
  elif _isa(nd_,_IF):
   if nd_.level and nd_.level-1<=len(pkg_p):
    if(rk:=(nd_.level,nd_.module))not in rel_c:
     d0,mps=len(pkg_p)-(nd_.level-1),(tuple(p for p in nd_.module.split(".")if p)if nd_.module else());u_,bk,bf=_walk_from(anc_u[d0],d0,anc_b[d0],mps)
     if is_leg and u_ is None and not bk:d0=0;u_,bk,bf=_walk_from(mt,0,(0,None),mps)if mps else(mt,0,None)
     rel_c[rk]=(u_,bk,bf,d0,mps)
    _emit_if(*rel_c[rk],None,nd_.names)
   elif not nd_.level and nd_.module:
    if(mk:=nd_.module)not in abs_c:mps=tuple(p for p in mk.split(".")if p);u_,bk,bf=_walk_from(mt,0,(0,None),mps);abs_c[mk]=(u_,bk,bf,0,mps,sib.get(mps[0])if(not bk and sib and mps)else None)
    _emit_if(*abs_c[mk],nd_.names)
  elif _isa(nd_,ast.ExceptHandler)and not is_test and _is_broad_exc(nd_.type)and len(nd_.body) ==1 and(_isa(nd_.body[0],ast.Pass)or(_isa(nd_.body[0],ast.Expr)and _isa(nd_.body[0].value,_Co))):susp.append(_f("SWALLOWED-EXCEPT",rel,_sp_pos(nd_.lineno,nd_.col_offset),"Broad `except: pass` silently discards failures; narrow exception type or surface a warning"))
  nc_= (_mk_cls(cn_,_walk_tr(bm_tr,f"_{cn_}")if bm_tr else None,_walk_tr(bf_tr,f"_{cn_}")if bf_tr else None)if(cn_:=nd_.name.lstrip("_"))else None)if _isa(nd_,_Cl)else ci_
  st_c.extend((ch,nc_)for ch in _ic(nd_))
 eff_sec=_sc.secret_lines_in_text(text,is_test=False)if sec_lines is None else sec_lines;ln_idx,sec_sorted,arg_nts= (eff_idx or _sc.line_index(text),sorted(eff_sec),[])if eff_sec else(eff_idx,None,[])
 if not is_test:conf.extend(_parg.scan_unused_argparse(rel,text,[*fns,*([ast.FunctionDef(name="<module>",args=ast.arguments(posonlyargs=[],args=[],kwonlyargs=[],kw_defaults=[],defaults=[]),body=tree.body,decorator_list=[])]if tree.body else[])],mod_bm,mod_bf,eff_sec,ln_idx,sec_sorted,_sp_pos,(_walk_scope,_tgt_names,_collect_bi,_nested_free,fn_cls,_match_priv_trie,_reach_ids,ex_sh),notes=arg_nts))
 if any(h in rel.lower()for h in _PARITY_FILE_HINTS):
  for fn in fns:
   if not any(k in(low_fn:=fn.name.lower())for k in("parity","causal","blind","grad","backward")):continue
   if "causal" in low_fn and re.search(r"\.sum\(\)\s*(?:\.\s*backward\(|\n[\s\S]{0,120}\.backward\()",seg:="".join(plns[fn.lineno-1:_ga(fn,"end_lineno",fn.lineno)]))and "randn" not in seg:susp.append(_f("CAUSAL-UNWEIGHTED-SUM",rel,_sp_pos(fn.lineno,fn.col_offset),f"`{_disp_id(fn.name)}()` uses unweighted `.sum()` before `.backward()`; signed leaks [a, -a] can cancel to 0"))
   if "parity" in low_fn:
    rg_c,has_and_rg,has_cmp_rg,po_st={},False,False,[(fn,False)]
    while po_st:
     nd,seen=po_st.pop()
     if not seen:po_st.append((nd,True));po_st.extend((c,False)for c in _ic(nd));continue
     rg_c[id(nd)]=1 if(_isa(nd,_At)and nd.attr=="requires_grad")else sum(rg_c.get(id(c),0)for c in _ic(nd));(_isa(nd,ast.Compare)and any(_isa(o,(ast.Eq,ast.NotEq))for o in nd.ops)and sum(rg_c.get(id(p),0)>0 for p in(nd.left,*nd.comparators))>=2 and(has_cmp_rg:=True));(_isa(nd,ast.If)and _isa(nd.test,ast.BoolOp)and _isa(nd.test.op,ast.And)and sum(rg_c.get(id(v),0)>0 for v in nd.test.values)>=2 and(has_and_rg:=True))
    if has_and_rg and not has_cmp_rg:susp.append(_f("PARITY-SILENT-DETACH-SKIP",rel,_sp_pos(fn.lineno,fn.col_offset),f"`{_disp_id(fn.name)}()` gates backward parity on `both requires_grad` without mismatch rejection; a detached candidate can silently pass"))
 return conf,susp,sorted(set(imps)),tfs,True,("; ".join(arg_nts[:8]) + (f" (+{len(arg_nts) -8} more)" if len(arg_nts) >8 else "")if arg_nts else None)
