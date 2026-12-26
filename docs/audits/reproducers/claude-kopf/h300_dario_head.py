"""Kopf-Kopie von /c/tmp/h302/h300_dario_pr.py (Integration 3b, 23.12.2026).

Warum: Seit #1144 (H301-01, Owner-Entscheid 21.12.) ist die
Kapitalbezugssteuer eine Kundeneingabe. Ohne Erfassung wird nichts abgezogen,
die Ledger-Quelle ist «nicht_beruecksichtigt». Das Original rechnet in
``--payout`` fest mit 10 % Steuer auf den 3a-Bezug und ist damit veraltet
(rot ab Merge #1144, Bisektion 07b82a8a grün / 45df6681 rot). Das Original
bleibt unverändert. Geändert ist NUR die Payout-Variante; alle übrigen Fälle
und Erwartungen sind wörtlich übernommen.

Payout-Varianten:
  --payout       ohne Steuereingabe: 3a-Bezug brutto = netto 3'500'000 Rappen,
                 Abzug 0, Ledger-Quelle «nicht_beruecksichtigt» im Produkt
  --payout-tax   Kapitalbezugssteuer 10 % über den regulären Eingabeweg
                 (PUT /clients/{id}/wealth-positions/{id},
                 pension_lumpsum_tax_bps=1000, Feld «maw-pension-tax-pct»):
                 3a-Bezug netto 3'150'000, Produkt auf den Rappen gleich
  --mutate-ignore-tax-input  (nur mit --payout-tax) ersetzt zur Laufzeit
                 pension_lumpsum_tax_detail durch eine Fassung, die die Eingabe
                 ignoriert -> muss rot werden
Aufruf: python -B h300_dario_head.py <repo> --compare [--past|--horizon|--payout|--payout-tax]
"""
"""python -B h300_dario.py PRODUCT_GIT [--compare]. Use the product test venv for --compare."""
import ast,subprocess,sys,os,tempfile,json,math
from pathlib import Path
from decimal import Decimal as D, ROUND_HALF_UP
from datetime import date
repo=Path(sys.argv[1]).resolve()
# h302-horiz: Prueflauf am PR-Kopf (HEAD statt festem SHA); Paritaet gegen den Vertrag des Kopfes.
SHA=subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD"]).decode().strip()
def blob(path):return subprocess.check_output(["git","-C",str(repo),"show",SHA+":"+path]).decode()
def cents(v):return int(D(v).quantize(D(1),rounding=ROUND_HALF_UP))
# Explicit synthetic deposit mix 60/25/0/10/5; no linked inflation, payout or interest.
payout_tax="--payout-tax" in sys.argv
variant="--payout" in sys.argv or payout_tax
# Kopf (#1144): Steuer nur aus der Kundeneingabe; ohne Eingabe kein Abzug.
PAYOUT_NET=3150000 if payout_tax else 3500000
dep_rate=D(".60")*660+(D(".40") if variant else D(".25"))*220+(0 if variant else D(".05")*120)
rate=cents(dep_rate*25000/125000)
years=range(2026,2082)
show={2026,2027,2028,2029,2030,2063,2081}
def path(prospective):
    v=12500000
    for y in years:
        cf=700000 if y<=2063 else 0
        if prospective and y==2026:
            # Owner-facing comparison: one remaining model month, geometric growth.
            cf=cents(D(6500000)/12)-cents(D(5800000)/12)
            growth=(1+D(rate)/10000)**(D(1)/12)
        else:growth=1+D(rate)/10000
        v=cents(D(v)*growth)+cf+(PAYOUT_NET if variant and y==2063 else 0)
        yield v
ref=list(path(False)); prospective=list(path(True))
print("annual bucket-model bps",rate,"year/full-year/prospective (rappen)",[(y,ref[y-2026],prospective[y-2026]) for y in sorted(show)])
# Read raw inputs, not mortality functions.
tree=ast.parse(blob("ares-backend/services/mortality/bfs.py"))
tables={n.target.id:ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.AnnAssign) and getattr(n.target,"id","") in ("_Q_MALE","_Q_FEMALE")}
def survival(q,a):
    s=[1.]
    for x in q[a:]:s.append(s[-1]*(1-x))
    return s
for age in (28,30,50,65,80,90):
    m,f=[survival(tables[k],age) for k in ("_Q_MALE","_Q_FEMALE")]
    pair=[u+v-u*v for u,v in zip(m,f)]
    print(age,[(round(.5+sum(s[1:]),2),next(i for i,v in enumerate(s) if v<=.5),next(i for i,v in enumerate(s) if v<=.2)) for s in (m,f,pair)])
if "--compare" not in sys.argv:sys.exit()
assert subprocess.check_output(["git","-C",str(repo),"rev-parse","HEAD"]).decode().strip()==SHA
assert not subprocess.check_output(["git","-C",str(repo),"diff","HEAD","--name-only","--","ares-backend","ares-desktop/frontend"]).strip()
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
    for k in "HOME USERPROFILE APPDATA LOCALAPPDATA TEMP TMP WIN_PD_OVERRIDE_APPDATA WIN_PD_OVERRIDE_LOCAL_APPDATA".split():os.environ[k]=td
    os.environ.update(DB_PATH=td+"/tmp.db",DATABASE_URL="",PYTHONDONTWRITEBYTECODE="1")
    sys.dont_write_bytecode=True
    sys.path.insert(0,str(repo/"ares-backend"))
    from tests.test_h9_ist_projection_basis import _seed,Base,WealthPosition,Cashflow,Client,create_engine,sessionmaker
    from routers import allocation,clients
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from services.valuation_clock import bound_valuation_date
    from unittest.mock import patch
    class ClockDate(date):
        @classmethod
        def today(cls):return cls(2026,12,21)
    with patch("datetime.date",ClockDate),bound_valuation_date(ClockDate.today()):
        eng=create_engine("sqlite:///"+td+"/case.db",connect_args={"check_same_thread":False})
        Base.metadata.create_all(eng)
        with sessionmaker(eng,expire_on_commit=False)() as db:
            user=_seed(db); c=db.get(Client,"cl-ist");c.date_of_birth="1998-09-12";c.salutation="Herr"
            w=db.get(WealthPosition,"wp-depot");w.current_value_rappen=2500000
            w.alloc_equities_bps=6000;w.alloc_bonds_bps=2500;w.alloc_liquidity_bps=1000;w.alloc_alternatives_bps=500
            pos=[dict(id="wp-depot",position_type="Depot",assignment=w.assignment,current_value_rappen=2500000,alloc_equities_bps=6000,alloc_bonds_bps=2500,alloc_liquidity_bps=1000,alloc_alternatives_bps=500,currency="CHF")]
            for i,(kind,label,amt,scope) in enumerate([("Liquidität","Konto",6500000,w.assignment),("Vorsorge","3a",3500000,"Anderes Vermögen")]):
                args=dict(position_type=kind,assignment=scope,current_value_rappen=amt,currency="CHF")
                if i:args.update(pension_type="Säule 3a",pension_vehicle="Konto")
                pos.append(dict(args,id="h300-"+str(i)));db.add(WealthPosition(**args,id="h300-"+str(i),label=label,client_id=c.id,created_at=w.created_at,updated_at=w.updated_at))
            if variant:
                from models.mandates import Mandate
                db.get(Mandate,"m-ist").retirement_year=2063
                w.alloc_bonds_bps=4000;w.alloc_liquidity_bps=w.alloc_alternatives_bps=0
                pos[0].update(alloc_bonds_bps=4000,alloc_liquidity_bps=0,alloc_alternatives_bps=0)
            cf=db.get(Cashflow,"cf-lohn");cf.amount_rappen=6500000;cf.valid_until="2063-10-01"
            db.add(Cashflow(id="h300-e",client_id=c.id,cashflow_type="Expense",label="Kosten",amount_rappen=5800000,currency="CHF",frequency=cf.frequency,nature=cf.nature,valid_until=cf.valid_until,created_at=w.created_at,updated_at=w.updated_at));db.commit()
            app=FastAPI()
            for router in (allocation.router,clients.router):
                for r in router.routes:
                    if r.path.endswith(("/ist-projection-basis","/cashflow-projection")):
                        app.add_api_route(r.path,r.endpoint,methods=["GET"],response_model=r.response_model)
            for mod in (allocation,clients):
                app.dependency_overrides[mod.get_db]=lambda:db
                app.dependency_overrides[mod.get_current_user]=lambda:user
            if payout_tax:
                # Regulaerer Eingabeweg aus #1144: Positions-Update mit Steuersatz (Feld «maw-pension-tax-pct»).
                from routers import wealth as wealth_router
                for r in wealth_router.router.routes:
                    if r.path=="/clients/{client_id}/wealth-positions/{wp_id}" and "PUT" in r.methods:
                        app.add_api_route(r.path,r.endpoint,methods=["PUT"],response_model=r.response_model)
                app.dependency_overrides[wealth_router.get_db]=lambda:db
                app.dependency_overrides[wealth_router.get_current_user]=lambda:user
            if "--mutate-ignore-tax-input" in sys.argv:
                import services.portfolio_engine_pension_positions as _pp
                _pp.pension_lumpsum_tax_detail=lambda position,gross_rappen:(0,_pp.TAX_SOURCE_NOT_CONSIDERED,_pp.TAX_NOT_CONSIDERED_TEXT)
                print("MUTATION: Steuereingabe wird ignoriert")
            api=TestClient(app)
            if payout_tax:
                r=api.put("/clients/cl-ist/wealth-positions/h300-1",json={"pension_lumpsum_tax_bps":1000})
                assert r.status_code==200,(r.status_code,r.text)
                assert r.json().get("pension_lumpsum_tax_bps")==1000,r.json()
                pos[2]["pension_lumpsum_tax_bps"]=1000
                print("Steuereingabe erfasst: 3a pension_lumpsum_tax_bps",r.json().get("pension_lumpsum_tax_bps"))
            def get(s):
                r=api.get(s);assert r.status_code==200,(r.status_code,r.text);return r.json()
            basis=get("/mandates/m-ist/ist-projection-basis")
            flows=get("/clients/cl-ist/cashflow-projection?mandate_id=m-ist")
            print("API",basis["expected_return_bps"],basis["total_base_rappen"],basis["foundation_in_net_wealth_rappen"],basis["cma"]["assumption_set_name"],[(r["year"],r["net_rappen"]) for r in flows["years"] if r["year"] in show])
            # Actual source functions, inject only view state and formatting/context helpers.
            files="\n".join(blob("ares-desktop/frontend/"+f) for f in ("ares-main-09.js","ares-main-12.js"))
            names="wealthProjectionInputs wealthScopePositions inferPositionBucketMixBps isExternalPensionPosition pensionProjectionRateBps mortgageLiabilityAndPledgedSeriesRappen cashflowProjectionComponents cashflowProjectionComponentRow currentCashflowProjectionComponentSeries buildCurrentWealthProjection buildBaselineProjectionFromComponentSeries projectionHorizonYears projectionYearLabels istFirstYearMonths".split()
            from re import search,M,S
            names=[n for n in names if search(r"^function "+n+r"\(",files,M)]
            js="\n".join(search(r"^function "+name+r"\(.*?^\}",files,M|S)[0] for name in names)
            SEP="pensionYearSeriesRappen" in files; STUB=int(flows.get("first_year_months",12))
            js+="\nconst activeClientWealthPositions=()=>"+json.dumps(pos)+";const istProjectionServerBasisFor=()=>("+json.dumps(basis)+");const activeClientCashflowProjection=()=>("+json.dumps(flows)+");"
            js+="""
const activeClientCashflowSummary=()=>({amount_currency:'CHF'}),summaryRecurringNetCashflowRappen=()=>700000,summaryCapitalNetCashflowRappen=()=>0,summaryTotalNetCashflowRappen=()=>700000,positionsCurrency=()=>'CHF',appCurrency=()=>'CHF',ccyOf=x=>x,sameCcy=(a,b)=>a===b?a:null,loadIstHorizonOverride=()=>null,simulationPayload=()=>null,projectionSeriesCagrBps=()=>0;
const p=buildCurrentWealthProjection('total',null,Array.from({length:57},(_,i)=>2026+i)); console.log(JSON.stringify([p.expectedReturnBps,p.seriesRappen]));
"""
            bps,actual=json.loads(subprocess.check_output(["node","-"],input=js,text=True,encoding="utf8"))
            print("UI",bps,[(y,actual[y-2025],actual[y-2025]-ref[y-2026]) for y in sorted(show)])
            print("series length",len(actual),"flow years",len(flows["years"]),flows["years"][-1]["year"],flows.get("life_expectancy_year"))
            print("full series last",actual[-1]); actual=actual[:57]  # h302: Horizont ab #1135 bis 2082; verglichen werden 2026..2081
            assert len(actual)==57 and actual[0]==12500000
            # Eigene Rechnung nach dem Vertrag des Kopfes: SEP = 3a als gebundene Serie (0 %),
            # Topf = Konto+Depot; STUB = Restmonate des ersten Jahres (Rendite (1+r)^(m/12), Fluss ab Stichtag).
            bound=3500000 if SEP else 0
            r_free=cents(dep_rate*25000/(125000-bound//100)) if SEP else rate
            def own(js_float):
                v=12500000-bound; out=[]
                for i,y in enumerate(years):
                    net=(cents(D(6500000*STUB)/12)-cents(D(5800000*STUB)/12)) if (i==0 and STUB<12) else (700000 if y<=2063 else 0)
                    net+=PAYOUT_NET if variant and y==2063 else 0
                    g=(STUB/12 if i==0 else 1)
                    if js_float:v=math.floor(v*math.pow(1+r_free/10000,g)+.5)+net
                    else:v=cents(D(v)*(1+D(r_free)/10000)**D(g) if g!=1 else D(v)*(1+D(r_free)/10000))+net
                    out.append(v+(bound if (not variant or y<2063) else 0))
                return out
            mine=own(True); mine_dec=own(False)
            print("own model SEP",SEP,"STUB",STUB,"r_free bps",r_free,[(y,mine[y-2026]) for y in sorted(show)])
            assert actual[1:]==mine,[(y,a,b) for y,a,b in zip(years,actual[1:],mine) if a!=b][:5]
            assert max(abs(a-b) for a,b in zip(mine,mine_dec))<=1
            if SEP:
                rate=r_free
                prospective=[cents(D(9000000)*(1+D(rate)/10000)**(D(1)/12))+cents(D(6500000)/12)-cents(D(5800000)/12)+bound]
            from services.portfolio_engine import BUCKET_FIELDS
            import services.portfolio_engine_mc_simulation as _mc
            _simulate_bucket_path=_mc._simulate_bucket_path;_scope_year_step=getattr(_mc,"_scope_year_step",None)
            zero=dict.fromkeys(BUCKET_FIELDS,0)
            targets=dict(zero,equities=5000,liquidity=5000)
            start=dict(zero,equities=4500000,liquidity=4500000)
            cap=dict.fromkeys(BUCKET_FIELDS,10000)
            det,_=_simulate_bucket_path(start_values=start,returns_by_asset=dict(zero,equities=1000),cashflow_series_rappen=[700000]*2,targets=targets,minimums=zero,maximums=cap,start_year=2026,rebalance_mode="calendar")
            state=[start.copy(),0]; scoped=[sum(start.values())]
            for _ in range(2 if _scope_year_step else 0):
                _scope_year_step(state,dict.fromkeys(BUCKET_FIELDS,1.)|{"equities":1.1},700000,rebalance=("calendar",targets,zero,cap,0))
                scoped.append(sum(state[0].values())-state[1])
            assert det==[9000000,10150000,11357500] and (scoped==det or not _scope_year_step),(det,scoped)
            print("SOLL synthetic 2-year control",det,scoped)
            from services.mortality.bfs import BFS_2020_2022
            for age in (30,50,65,80,90):
                for k,sex in (("_Q_MALE","M"),("_Q_FEMALE","F")):
                    assert abs(BFS_2020_2022.life_expectancy(age,sex)-(.5+sum(survival(tables[k],age)[1:])))<1e-8
            from services.cashflow_timeline import net_cashflow_series
            both=db.query(Cashflow).filter(Cashflow.client_id==c.id).all()
            for row in both:row.valid_from="2020-01-01"
            db.commit()
            ui_first=get("/clients/cl-ist/cashflow-projection?mandate_id=m-ist")["years"][0]["net_rappen"]
            engine_first=net_cashflow_series(both,1,start_year=2026)[0]
            assert get("/mandates/m-ist/ist-projection-basis")["total_base_rappen"]==12500000
            print("past January anniversary: UI vs engine",ui_first,engine_first)
            if "--past" in sys.argv:assert ui_first==engine_first,"H300: settled January payment counted again"
            if "--horizon" in sys.argv:
                from services.mortality.horizon import life_expectancy_year_from_mandate
                from services.planning_horizon import life_expectancy_year_for
                from models.mandates import Mandate
                mandate=db.get(Mandate,"m-ist")
                h1=life_expectancy_year_for(c,mandate);h2=life_expectancy_year_from_mandate(mandate,client=c,reference_year=2026)
                print("absolute auto years",h1,h2)
                assert h1==h2,"H300: automatic end years disagree"
            if variant:
                transfers=[t for t in flows.get("pension_transfers") or [] if t.get("source_label")=="3a" or t.get("source_position_id")=="h300-1"]
                print("pension_transfers 3a",[(t.get("gross_withdrawal_rappen"),t.get("lumpsum_tax_rappen"),t.get("net_advisory_inflow_rappen"),t.get("tax_source")) for t in transfers])
                assert transfers,flows.get("pension_transfers")
                if payout_tax:
                    assert all(t.get("tax_source")=="erfasst_satz" and t.get("lumpsum_tax_rappen")==350000 for t in transfers),transfers
                else:
                    assert all(t.get("tax_source")=="nicht_beruecksichtigt" and t.get("lumpsum_tax_rappen")==0 for t in transfers),transfers
                assert flows["years"][2063-2026]["pension_payout_rappen"]==PAYOUT_NET,(flows["years"][2063-2026]["pension_payout_rappen"],PAYOUT_NET)
                grow37=(cents(D(actual[37]-bound)*(1+D(rate)/10000))+bound) if SEP else cents(D(actual[37])*(1+D(rate)/10000))
                print("payout event year: total change vs normal growth+saving",actual[38]-(grow37+700000))
                assert actual[38]-(grow37+700000)==PAYOUT_NET-3500000, "H300: transfer changes total by other than the recorded tax"
            assert abs(actual[1]-prospective[0])<=100,"H300: full first year applied to December balance"
