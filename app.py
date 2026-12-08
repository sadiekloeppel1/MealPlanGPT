import os
import hashlib
from datetime import date,timedelta
import pandas as pd
import streamlit as st
from retrieval import load_recipes,rank,normalize,recipe_index_path,local_only
from ai import scan,generate,generate_recipe
from styles import apply_styles, recipe_heading
from smart_kitchen import export_pantry, parse_pantry, shopping_items
from cookbook import entry, parse_book, export_book, context, MAX_RECIPES
from inventory import FACTORS, grams, pantry_days, allocate
from structured import render_recipe
from nutrition import analyze, check_targets, LABELS, goal_penalty
from nutrition_catalog import catalog_status, nutrition_context, retry_catalog, INDEX, ARCHIVE
from planner import plan_meals, combined_shopping, rescued_items, MAX_DAYS, MAX_MEALS, MEAL_ORDER
from insights import URGENCY, timeline_rows, rescued_from, waste_summary, nutrition_label_html, NUTRITION_CSS
import altair as alt

st.set_page_config(page_title='MealPlanGPT',page_icon='🍲',layout='wide')
apply_styles()
st.markdown(NUTRITION_CSS,unsafe_allow_html=True)
metrics = st.container()
def read_setting(name, default=''):
    # Never print secret values or raw exceptions, which may contain secrets.
    def inspect(value):
        if value is None:
            return '', 'not found'
        if not isinstance(value, str):
            return '', 'not a text value'
        value = value.strip()
        if not value:
            return '', 'empty'
        if name == 'OPENAI_API_KEY' and (
            value.lower().startswith(('your-', 'your_', 'sk-proj-your', 'replace'))
            or value.upper() == 'YOUR_ACTUAL_API_KEY'
            or value.lower() in ('placeholder', 'your actual api key')
        ):
            return '', 'example placeholder, not a real key'
        return value, 'loaded'

    try:
        value, secret_status = inspect(st.secrets.get(name))
        if value:
            return value, 'Streamlit secrets: loaded'
    except Exception as exc:
        secret_status = 'unavailable (' + type(exc).__name__ + ')'

    value, env_status = inspect(os.getenv(name))
    if value:
        return value, 'Environment variable: loaded'
    return default, ('Streamlit secrets: ' + secret_status
                     + '; environment variable: ' + env_status)

key, key_status = read_setting('OPENAI_API_KEY')
model, _ = read_setting('OPENAI_MODEL', 'gpt-4.1-mini')
print('MealPlanGPT startup diagnostic: OpenAI API key detected:', bool(key),
      '|', key_status, flush=True)
for name,value in {'inventory':[], 'messages':[], 'cooked':[], 'last_recipe':'', 'refs':[], 'editor_version':0,'detected':[], 'recipe_count':0,'cookbook':[], 'include_book':True,'last_structured':None,'last_nutrition':None,'last_cooked':False,'used_titles':[],'last_report':[],'meal_plan':None,'rescued_log':[],'last_rescued':[]}.items():
    if name not in st.session_state: st.session_state[name]=value
@st.cache_resource(show_spinner=False)
def corpus(): return load_recipes()
with st.sidebar:
    st.header('Settings')
    if not key:
        st.warning('Configure OPENAI_API_KEY in Streamlit secrets to enable AI features.')
        st.caption('API configuration status: ' + key_status)
    else:
        st.caption('OpenAI API key detected. API access is checked when you request an AI feature.')
    with st.expander('RAG datasets and diagnostics', expanded=False):
        st.caption('Local indexes are preferred. OpenAI still needs an internet connection.')
        st.write('RecipeNLG index: ' + ('Present on disk' if recipe_index_path().is_file() else 'Not prepared'))
        st.write('USDA nutrition: ' + ('Index present on disk' if INDEX.is_file() else 'Local archive present' if ARCHIVE.is_file() else 'Not prepared'))
        st.caption('Dataset downloads: ' + ('Disabled (local-only mode)' if local_only() else 'Allowed when local indexes are missing'))
        if st.button('Load / check recipe dataset'):
            try:
                with st.spinner('Loading RecipeNLG…'):
                    rows=corpus()
                st.session_state['recipe_data_status']=f'{len(rows):,} RecipeNLG records ready.'
                st.session_state['recipe_data_ok']=True
            except Exception as exc:
                st.session_state['recipe_data_status']=f'RecipeNLG unavailable ({type(exc).__name__}). See data/README.md.'
                st.session_state['recipe_data_ok']=False
        if 'recipe_data_status' in st.session_state:
            (st.success if st.session_state['recipe_data_ok'] else st.error)(st.session_state['recipe_data_status'])
        if st.button('Load / retry nutrition dataset'):
            with st.spinner('Preparing local nutrition records…'):
                rows,error=retry_catalog()
            st.session_state['nutrition_data_status']=f'Nutrition unavailable ({error}). See data/README.md.' if error else f'{len(rows):,} USDA nutrition records ready.'
            st.session_state['nutrition_data_ok']=not bool(error)
        if 'nutrition_data_status' in st.session_state:
            (st.success if st.session_state['nutrition_data_ok'] else st.error)(st.session_state['nutrition_data_status'])
    allergies=st.text_input('Allergies / dietary restrictions',max_chars=500)
    use_all=st.checkbox('Try to use every available ingredient')
    with st.expander('Cooking preferences',expanded=False):
        servings=st.selectbox('Servings',['No preference',1,2,3,4,5,6,8])
        time_limit=st.selectbox('Maximum cooking time',['No preference','15 minutes','30 minutes','45 minutes','60 minutes','90 minutes'])
        cuisine=st.selectbox('Preferred cuisine',['Any','American','Italian','Mexican','Chinese','Japanese','Indian','Mediterranean','Other'])
        skill=st.selectbox('Cooking experience',['Any','Beginner','Intermediate','Advanced'])
        equipment=st.multiselect('Available appliances (empty = unspecified)',['Stovetop','Oven','Air fryer','Slow cooker','Microwave','Pressure cooker','Grill'])
    preferences={'servings':servings,'maximum_total_time':time_limit,'cuisine':cuisine,'skill':skill,'available_appliances':equipment}
    with st.expander('Single-meal nutrition goals (per serving)',expanded=False):
        st.caption('Optional meal-level targets, not daily intake prescriptions. Set only the rules you want.')
        st.caption('Nutrition uses local USDA data, no separate key. Check or retry in RAG datasets and diagnostics.')
        targets={}
        for field,label,default,step,maximum in [
            ('calories_max','Maximum calories (kcal)',800,25,5000),
            ('protein_min','Minimum protein (g)',30,5,300),
            ('carbs_max','Maximum carbohydrates (g)',60,5,500),
            ('fat_max','Maximum fat (g)',35,5,300),
            ('fiber_min','Minimum fiber (g)',5,1,100),
            ('sodium_max','Maximum sodium (mg)',800,50,10000)]:
            if st.checkbox(label,key='enable_'+field):
                targets[field]=st.number_input(label+' target',min_value=1,max_value=maximum,value=default,step=step,key='value_'+field)
        st.caption('Targets apply to one serving of the generated recipe. Estimates depend on ingredient weights and USDA matches. If a rule cannot be verified it will be flagged, not counted as met.')
    st.caption('Dates are planning signals, not proof of food safety. Check storage and condition independently.')
    if st.button('Reset session'):
        for n in ['inventory','messages','cooked','last_recipe','refs','detected']: st.session_state[n]=[] if n!='last_recipe' else ''
        st.session_state.recipe_count=0; st.session_state.last_structured=None; st.session_state.last_nutrition=None; st.session_state.last_cooked=False; st.session_state.used_titles=[]; st.session_state.last_report=[]; st.session_state.meal_plan=None; st.session_state.rescued_log=[]; st.session_state.last_rescued=[]; st.session_state.editor_version+=1; st.rerun()
    st.caption('Nutrition goals are included in AI generation requests. Nutrition retrieval is local; only selected nutrient records and recipe context are sent to OpenAI.')
    st.caption('Photos and pantry/chat context are sent to the configured AI provider when you request analysis. Avoid personal information. History and cookbook are session-only unless you export your cookbook. Saved recipes may be sent to the AI when cookbook context is enabled.')
kitchen, recipes, plan_tab, assistant, book_tab = st.tabs(['My Kitchen','Recipe Generator','Meal Plan','AI Cooking Assistant','Your Cookbook'])
with kitchen:
    st.subheader('1 · Scan your fridge (optional)')
    photo=st.file_uploader('Upload a JPG, PNG or WEBP',type=['jpg','jpeg','png','webp'])
    if photo:
        st.image(photo,width=320)
        if st.button('Identify ingredients',disabled=not key):
            try:
                with st.spinner('Analyzing visible food…'): st.session_state.detected=scan(key,model,photo.getvalue())
            except Exception as e: st.error(f'Image analysis failed ({type(e).__name__}). Try a clearer image or enter ingredients manually.')
    if st.session_state.detected:
        st.write('Review detected items before adding:')
        selected=st.multiselect('Detected ingredients',st.session_state.detected,default=st.session_state.detected)
        if st.button('Add confirmed ingredients'):
            existing={normalize(r['Ingredient']) for r in st.session_state.inventory}
            st.session_state.inventory += [{'Ingredient':x,'Expiration':None,'Quantity':None,'Unit':'g'} for x in selected if normalize(x) not in existing]
            st.session_state.detected=[]; st.session_state.editor_version+=1; st.rerun()
    st.subheader('2 · Confirm your pantry')
    if st.button('Load example pantry'):
        st.session_state.inventory=[{'Ingredient':n,'Expiration':date.today()+timedelta(days=d),'Quantity':q,'Unit':'g'} for n,d,q in [('chicken breast',1,900),('spinach',2,300),('rice',180,1000),('onion',8,350),('cheddar cheese',10,250)]]
        st.session_state.editor_version+=1; st.rerun()
    st.caption('Enter optional weights in grams, kg, oz or lb. Use separate rows for batches with different dates. Blank quantities remain unverified.')
    editor_id=f'pantry_{st.session_state.editor_version}'
    base_key='pantry_base_'+editor_id
    if base_key not in st.session_state:
        for old_key in list(st.session_state.keys()):
            if old_key.startswith('pantry_base_') and old_key!=base_key: del st.session_state[old_key]
        # Freeze the base for this widget so row-edit diffs are not applied twice.
        frame=pd.DataFrame(st.session_state.inventory,columns=['Ingredient','Expiration','Quantity','Unit'])
        frame['Expiration']=pd.to_datetime(frame['Expiration']).dt.date
        frame['Quantity']=pd.to_numeric(frame['Quantity'],errors='coerce').astype(float)
        frame['Unit']=frame['Unit'].fillna('g')
        st.session_state[base_key]=frame
    edited=st.data_editor(st.session_state[base_key],num_rows='dynamic',hide_index=True,key=editor_id,column_config={'Ingredient':st.column_config.TextColumn(required=True),'Expiration':st.column_config.DateColumn('Expiration date',format='YYYY-MM-DD'),'Quantity':st.column_config.NumberColumn('Quantity',min_value=0.0,format='%.2f'),'Unit':st.column_config.SelectboxColumn('Unit',options=list(FACTORS),default='g')},use_container_width=True)
    inventory=[]
    for _,r in edited.iterrows():
        if pd.isna(r['Ingredient']) or not str(r['Ingredient']).strip(): continue
        n=str(r['Ingredient']).strip(); d=None if pd.isna(r['Expiration']) else pd.Timestamp(r['Expiration']).date()
        q=None if pd.isna(r['Quantity']) else float(r['Quantity']); u='g' if pd.isna(r['Unit']) else r['Unit']
        try: grams(q,u)
        except ValueError as e: st.warning(str(e)); q=None; u='g'
        inventory.append({'Ingredient':n,'Expiration':d,'Quantity':q,'Unit':u})
    pantry=pantry_days(inventory,date.today()); expired=list(dict.fromkeys(r['Ingredient'] for r in inventory if r['Expiration'] is not None and r['Expiration']<date.today()))
    st.session_state.inventory=inventory
    if expired: st.warning('Past-date items excluded: '+', '.join(expired))
    if any(d is None for d in pantry.values()): st.info('Unknown dates are allowed but receive no expiration urgency bonus.')
    st.subheader('Use It Before You Lose It')
    st.caption('Planning dates only; not a food safety assessment.')
    groups=[('Past date',[(n,-1) for n in expired],'red'),('Use soon (0–2 days)',[(n,d) for n,d in pantry.items() if d is not None and d<=2],'red'),('Coming up (3–7 days)',[(n,d) for n,d in pantry.items() if d is not None and 3<=d<=7],'orange'),('Later (8+ days)',[(n,d) for n,d in pantry.items() if d is not None and d>=8],'green'),('Unknown date',[(n,d) for n,d in pantry.items() if d is None],'gray')]
    cols=st.columns(3)
    cols[0].metric('Use soon',len(groups[1][1])); cols[1].metric('Past date',len(expired)); cols[2].metric('Unknown dates',len(groups[4][1]))
    timeline=timeline_rows(inventory,date.today())
    if timeline:
        today=date.today(); window=21  # keep the near term readable; later items pin to the right edge
        first=min(today,min(date.fromisoformat(r['Expiration']) for r in timeline))
        last=min(max(today,max(date.fromisoformat(r['Expiration']) for r in timeline)),today+timedelta(days=window))
        for r in timeline:
            real=date.fromisoformat(r['Expiration']); r['Shown']=min(real,last).isoformat()
            if real>last: r['Label']+=' ›'
            r['Today']=today.isoformat(); r['DateText']=real.strftime('%a %b %d, %Y')
        tl=pd.DataFrame(timeline)
        span=(last-first).days
        lo=first-timedelta(days=1); hi=last+timedelta(days=max(3,round(span*0.3)))  # room for the right-hand labels
        present=[u for u in URGENCY if u[1] in set(tl['Status'])]
        y=alt.Y('Ingredient:N',sort=list(dict.fromkeys(tl['Ingredient'])),title=None,axis=alt.Axis(ticks=False,domain=False,labelLimit=180,labelFontSize=13,labelColor='#512C20',labelOverlap=False))
        x=alt.X('Shown:T',title=None,scale=alt.Scale(type='utc',domain=[lo.isoformat(),hi.isoformat()]),axis=alt.Axis(format='%b %d',tickCount=7,grid=True,gridColor='#EBD8C7',domainColor='#D8B59A',labelColor='#765448'))
        tip=[alt.Tooltip('Ingredient:N'),alt.Tooltip('DateText:N',title='Date'),alt.Tooltip('Label:N',title='Time left'),alt.Tooltip('Amount:N')]
        base=alt.Chart(tl).encode(y=y)
        stems=base.mark_rule(strokeWidth=2,color='#D8B59A').encode(x=x,x2='Today:T')
        dots=base.mark_circle(size=150,opacity=1,stroke='#FFF5E8',strokeWidth=2).encode(x=x,color=alt.Color('Status:N',scale=alt.Scale(domain=[u[1] for u in present],range=[u[2] for u in present]),legend=alt.Legend(orient='top',title=None,labelColor='#512C20',labelFontSize=12)),tooltip=tip)
        labels=base.mark_text(align='left',dx=11,fontSize=12,color='#512C20').encode(x=x,text='Label:N',tooltip=tip)
        mark=pd.DataFrame({'d':[today.isoformat()],'t':['Today']})
        today_rule=alt.Chart(mark).mark_rule(strokeDash=[4,3],color='#512C20',strokeWidth=1.5).encode(x=alt.X('d:T',scale=alt.Scale(type='utc')))
        today_text=alt.Chart(mark).mark_text(align='left',dx=4,dy=-8,fontSize=11,fontWeight='bold',color='#512C20').encode(x=alt.X('d:T',scale=alt.Scale(type='utc')),y=alt.value(0),text='t:N')
        chart=(stems+today_rule+dots+labels+today_text).properties(height=alt.Step(34)).configure_view(stroke=None).configure(background='transparent')
        st.altair_chart(chart,use_container_width=True)
        if any(r['Label'].endswith('›') for r in timeline): st.caption(f'› means the date is more than {window} days away, so the dot is pinned to the right edge. Hover a dot for its exact date.')
        if groups[4][1]: st.caption('Not shown (no date entered): '+', '.join(n for n,_ in groups[4][1]))
    with st.expander('List view'):
        for title,items,color in groups:
            if items:
                with st.container(border=True):
                    st.markdown(f'**:{color}[{title}]**')
                    for n,d in sorted(items,key=lambda x:x[1] if x[1] is not None else 0):
                        left,right=st.columns([3,2]); left.text(n); right.write('Past date' if d==-1 else 'Unknown' if d is None else 'Today' if d==0 else f'{d} days left')
    log=st.session_state.rescued_log
    if log:
        summary=waste_summary(log)
        with st.container(border=True):
            st.markdown('**Saved from waste this session**')
            measured=f" · {summary['grams']/1000:.2f} kg measured" if summary['grams']>=1000 else f" · {summary['grams']:.0f} g measured" if summary['grams'] else ''
            st.caption(f"{summary['items']} soon-to-expire item(s) cooked before their date{measured}. Counted when you mark a recipe as cooked.")
            st.dataframe(pd.DataFrame([{'Cooked':x['date'],'Ingredient':x['Ingredient'],'Amount':'unknown' if x['grams'] is None else f"{x['grams']:g} g",'Days left':x['days_left'],'Recipe':x['recipe']} for x in reversed(log)]),hide_index=True,use_container_width=True)
    with st.expander('Keep your pantry'):
        st.caption('Export your inventory before leaving. Import replaces the current pantry only after confirmation.')
        st.download_button('Download pantry (JSON)',export_pantry(inventory),'mealplangpt-pantry.json','application/json')
        pantry_file=st.file_uploader('Import pantry JSON',type=['json'],key='pantry_import')
        replace=st.checkbox('Replace my current pantry with imported items')
        if st.button('Import pantry',disabled=pantry_file is None or not replace):
            try:
                st.session_state.inventory=parse_pantry(pantry_file.getvalue()); st.session_state.editor_version+=1; st.rerun()
            except (ValueError,TypeError,UnicodeError) as e: st.error(str(e))
    st.info('When your pantry is ready, open the Recipe Generator tab.')

def save_controls(text, prefix, structured_recipe=None):
    item=entry(text,structured_recipe)
    book=st.session_state.cookbook
    existing=next((r for r in book if r['id']==item['id']),None)
    if existing and structured_recipe is not None and not existing.get('structured'):
        existing['structured']=item['structured']
    a,b=st.columns(2)
    if a.button('Saved to cookbook' if existing else 'Save to Your Cookbook',key=prefix+'_save',disabled=existing is not None or len(book)>=MAX_RECIPES):
        book.append(item); st.rerun()
    if b.button('♥ Remove favorite' if existing and existing['favorite'] else '♡ Add to favorites',key=prefix+'_fav',disabled=existing is None and len(book)>=MAX_RECIPES):
        if existing: existing['favorite']=not existing['favorite']
        else: item['favorite']=True; book.append(item)
        st.rerun()

def saved_context():
    return context(st.session_state.cookbook) if st.session_state.get('include_book',False) else []

def nutrition_panel(result, rules, prefix, servings=None):
    if result is None:
        st.info('Nutrition not calculated. Use Calculate nutrition to retrieve local food records.')
        if rules: st.warning('Selected nutrition targets are unverified.')
        return
    values=result['per_serving']
    partial=result.get('known_subtotal',{})
    missing=result.get('missing_by_nutrient',{})
    checks=check_targets(result,rules)
    st.markdown(nutrition_label_html(result,checks,servings or 1),unsafe_allow_html=True)
    if any(values.get(n) is None for n in LABELS):
        st.warning('Incomplete nutrition data. Partial values are subtotals from available records, not full recipe totals. Missing values are not counted as zero. Affected goals cannot be verified.')
        for n,names in missing.items():
            if names: st.caption(f"{LABELS[n]} missing: {', '.join(dict.fromkeys(names))}")
    if checks:
        statuses={c['Status'] for c in checks}
        if statuses=={'Meets'}: st.success('All selected targets met by the available estimates.')
        else: st.warning('Not all selected nutrition targets are met or verifiable. Review or regenerate before relying on this meal.')
    if st.checkbox('Show local USDA ingredient matches and coverage',key='nutrition_sources_'+prefix):
        st.caption('Automatic generic food matches are estimates, not laboratory measurements or allergy verification. Review food descriptions and raw/cooked state. Missing nutrients are never treated as zero.')
        for a in result['sources']:
            st.write(f"{a['ingredient']} ({a['grams']:g} g) — {a.get('description',a['status'])}")
            if 'fdc_id' in a: st.markdown(f"[USDA record {a['fdc_id']}](https://fdc.nal.usda.gov/food-details/{a['fdc_id']}/nutrients) · text-match score {a['match_score']:.2f}")
            if a.get('match_note'): st.caption(a['match_note'])
            if a.get('missing_nutrients'): st.caption('Missing: '+', '.join(LABELS[n] for n in a['missing_nutrients']))

def make_recipe(ledger, when, meal_type, request, avoid=()):
    local_pantry=pantry_days(ledger,when)
    refs=rank(corpus(),local_pantry,excluded=avoid,k=5) if local_pantry else []
    history=st.session_state.messages+ [{'role':'user','content':'Previously marked cooked: '+x[:1000]} for x in st.session_state.cooked[-5:]]
    rows,error=catalog_status()
    if error: st.warning(f'Local nutrition dataset unavailable ({error}). Recipes still generate, but targets remain unverified. See data/README.md or retry in Settings.')
    nutrition_refs=nutrition_context(local_pantry) if rows else []
    def call(feedback=None):
        recipe=generate_recipe(key,model,ledger,when,meal_type,refs,history,request,allergies,use_all,saved_context(),preferences,targets,avoid,feedback,nutrition_references=nutrition_refs)
        return recipe, analyze(recipe) if rows else None
    recipe,nutrition=call()
    if targets and rows:
        checks=check_targets(nutrition or {},targets)
        if any(c['Status'] in ('Misses','Unknown') for c in checks):
            try:
                alternate, alternate_nutrition=call(checks)
                if goal_penalty(check_targets(alternate_nutrition or {},targets)) < goal_penalty(checks):
                    recipe,nutrition=alternate,alternate_nutrition
            except Exception:
                st.warning('Nutrition revision was unavailable; the original attempt remains flagged for review.')
    return recipe,nutrition,refs

def answer(request, is_recipe=False):
    try:
        with st.spinner('Retrieving recipes and generating a response…'):
            if is_recipe:
                structured,nut,refs=make_recipe(st.session_state.inventory,date.today(),st.session_state.get('generator_meal_type','Dinner'),request,st.session_state.used_titles[-30:])
                _,report=allocate(st.session_state.inventory,structured,date.today())
                result=render_recipe(structured,report)
                st.session_state.last_structured=structured; st.session_state.last_nutrition=nut; st.session_state.last_cooked=False; st.session_state.last_report=report
                st.session_state.used_titles.append(structured['title'])
                st.session_state.refs=refs
            else:
                refs=rank(corpus(),pantry,k=5) if pantry else []
                history=st.session_state.messages+ [{'role':'user','content':'Previously marked cooked: '+x[:1000]} for x in st.session_state.cooked[-5:]]
                result=generate(key,model,pantry,refs,history,request,allergies,use_all,saved_context(),preferences=preferences,excluded=expired,targets=targets)
            st.session_state.messages.extend([{'role':'user','content':request},{'role':'assistant','content':result}])
            if is_recipe:
                st.session_state.last_recipe=result; st.session_state.recipe_count+=1
        return True
    except Exception as e:
        st.error(f'Request failed ({type(e).__name__}). Check API access, model support, dataset availability and README setup.'); return False

# Process actions before rendering shared output so all tabs reflect the latest state.
with recipes:
    st.subheader('3 · Generate a meal')
    st.selectbox('Meal type',['Breakfast','Lunch','Dinner'],index=2,key='generator_meal_type')
    make=st.button('Generate recipe',type='primary',disabled=not key or not pantry)
    if make: answer('Generate one practical meal using my current pantry and prioritize soon-to-expire ingredients.',True)
    if st.button('Suggest a different recipe',disabled=not key or not pantry):
        answer('Suggest a substantially different recipe using the current pantry; avoid previous and cooked recipes.',True)
    st.caption('Uses the prepared local RecipeNLG index when available. Otherwise, if downloads are enabled, the first request may download the Kaggle archive (~638 MB) and save the processed index.')
    recipe_slot=st.container()
with assistant:
    st.subheader('4 · Ask your AI chef')
    st.caption('Ask for alternatives, substitutions or cooking advice. For structured nutrition estimates and inventory deductions, use Recipe Generator.')
    st.checkbox('Include saved cookbook recipes in AI context',key='include_book')
    chat_slot=st.container()
    with st.form('chat',clear_on_submit=True):
        prompt=st.text_input('Ask your cooking assistant',max_chars=1500)
        send=st.form_submit_button('Send',disabled=not key)
    if send and prompt.strip():
        if answer(prompt,False): st.session_state.recipe_count+=1; st.rerun()
with plan_tab:
    st.subheader('5 · Plan several days')
    st.caption('Each meal is planned against what the earlier meals leave behind, and the calendar moves forward, so soon-to-expire items are used first. Your actual pantry is not changed.')
    c1,c2,c3=st.columns([1,2,1])
    plan_days=c1.number_input('Days',min_value=1,max_value=MAX_DAYS,value=3,step=1)
    plan_meal_types=c2.multiselect('Meals each day',MEAL_ORDER,default=['Dinner'])
    plan_start=c3.date_input('Start date',value=date.today(),min_value=date.today())
    planned_count=int(plan_days)*len(plan_meal_types)
    too_many=planned_count>MAX_MEALS
    if too_many: st.warning(f'Up to {MAX_MEALS} meals per plan. Choose fewer days or meal types.')
    elif planned_count: st.caption(f'{planned_count} meal(s). Each meal is one AI request (two if nutrition targets need a revision), so this can take a minute.')
    if st.button('Generate meal plan',type='primary',disabled=not key or not pantry or not plan_meal_types or too_many):
        progress=st.progress(0.0,text='Starting meal plan…')
        def report_progress(done,total,when,meal):
            progress.progress(done/total,text=f'Planning {meal.lower()} for {when:%a %b %d} ({done+1} of {total})…' if meal else 'Meal plan ready.')
        try:
            result=plan_meals(st.session_state.inventory,plan_start,int(plan_days),plan_meal_types,make_recipe,avoid=st.session_state.used_titles[-30:],on_progress=report_progress)
            st.session_state.meal_plan=result
            st.session_state.used_titles+=[m['recipe']['title'] for m in result['meals']]
            st.session_state.recipe_count+=len(result['meals'])
        except Exception as e:
            st.error(f'Meal plan failed ({type(e).__name__}). Check API access, dataset availability and README setup.')
    result=st.session_state.get('meal_plan')
    if result:
        meals=result['meals']
        if result['error']: st.warning(result['error']+' The meals planned so far are shown below.')
        rescued=rescued_items(meals); shopping=combined_shopping(meals)
        m1,m2,m3=st.columns(3)
        m1.metric('Meals planned',f"{len(meals)} of {result['requested']}")
        m2.metric('Soon-to-expire items used',len(rescued))
        m3.metric('Items to buy',sum(not s.startswith('Check stock') for s in shopping))
        if rescued: st.success('Uses before they expire: '+', '.join(rescued))
        if meals:
            dates=list(dict.fromkeys(m['date'] for m in meals))
            for day_tab,day in zip(st.tabs([f'Day {i} · {d:%a %b %d}' for i,d in enumerate(dates,1)]),dates):
                with day_tab:
                    for idx,m in enumerate(meals):
                        if m['date']!=day: continue
                        r=m['recipe']
                        with st.container(border=True):
                            st.markdown(f"**{m['meal_type']}** · {r['title']}")
                            per=(m['nutrition'] or {}).get('per_serving',{})
                            facts=[f"{r['servings']} servings",f"{r['minutes']} min"]
                            if per.get('calories') is not None: facts.append(f"{per['calories']:.0f} kcal/serving")
                            if per.get('protein') is not None: facts.append(f"{per['protein']:.0f} g protein")
                            st.caption(' · '.join(facts))
                            if m['rescued']: st.caption('Uses soon-to-expire: '+', '.join(m['rescued']))
                            text=render_recipe(r,m['report'])
                            with st.expander('View recipe'):
                                st.markdown(text)
                                if m['nutrition'] is not None: nutrition_panel(m['nutrition'],targets,f'plan_{idx}',r['servings'])
                            save_controls(text,f'plan_{idx}',r)
            with st.container(border=True):
                st.subheader('Combined shopping list')
                st.caption('Totals across every planned meal, after using measured pantry stock. Review before shopping.')
                if shopping:
                    for s in shopping: st.markdown('- '+s)
                else: st.info('Nothing to buy based on measured stock.')
                plan_text='\n\n---\n\n'.join(f"Day {(m['date']-meals[0]['date']).days+1} ({m['date']:%a %b %d}) · {m['meal_type']}\n\n"+render_recipe(m['recipe'],m['report']) for m in meals)
                plan_text+='\n\n---\n\n## Combined shopping list\n\n'+('\n'.join('- '+s for s in shopping) or '- None')
                st.download_button('Download meal plan',plan_text,'mealplangpt-meal-plan.md','text/markdown')
            with st.expander('Pantry left after this plan (preview only)'):
                left=[{'Ingredient':r['Ingredient'],'Expiration':r['Expiration'],'Remaining':'unknown' if r.get('Quantity') is None else f"{r['Quantity']:.2f} {r.get('Unit','g')}"} for r in result['ledger']]
                st.dataframe(pd.DataFrame(left),hide_index=True,use_container_width=True)
                st.caption('Your real pantry only changes when you mark a recipe as cooked.')
        if st.button('Clear meal plan'):
            st.session_state.meal_plan=None; st.rerun()
    elif pantry:
        st.info('Choose days and meals, then generate a plan.')
    else:
        st.info('Add ingredients in My Kitchen first.')

with recipe_slot:
    if st.session_state.last_recipe:
        with st.container(border=True):
            recipe_heading()
            st.markdown(st.session_state.last_recipe)
        save_controls(st.session_state.last_recipe,'latest',st.session_state.last_structured)
        nutrition_panel(st.session_state.last_nutrition,targets,'latest',(st.session_state.last_structured or {}).get('servings'))
        with st.container(border=True):
            st.subheader('Your Shopping List')
            st.caption('Buy only what you need. Review the AI-suggested items and assumed staples before shopping.')
            rid=hashlib.sha256(st.session_state.last_recipe.encode()).hexdigest()[:20]
            list_key='shopping_'+rid
            if list_key not in st.session_state:
                st.session_state[list_key]=shopping_items(st.session_state.last_recipe)
            items=st.session_state[list_key]
            with st.form('shopping_add_'+rid,clear_on_submit=True):
                custom=st.text_input('Add an item',max_chars=250)
                if st.form_submit_button('Add to list') and custom.strip() and custom.strip() not in items and len(items)<100:
                    items.append(custom.strip()); st.rerun()
            remaining=[]; completed=0
            for i,item in enumerate(items):
                a,b=st.columns([5,1]); token=hashlib.sha256(item.encode()).hexdigest()[:20]
                if a.checkbox(item,key='shop_check_'+rid+token): completed+=1
                else: remaining.append(item)
                if b.button('Remove',key='shop_remove_'+rid+token): items.pop(i); st.rerun()
            if items:
                st.progress(completed/len(items),text=f'{completed} of {len(items)} items checked')
            else: st.info('No items extracted. Review the recipe and add anything you need manually.')
            st.download_button('Download remaining shopping list','\n'.join(remaining),'mealplangpt-shopping-list.txt','text/plain',key='shop_download_'+rid)

        if not st.session_state.last_cooked and st.session_state.last_structured:
            _,current_allocation=allocate(st.session_state.inventory,st.session_state.last_structured,date.today())
            with st.expander('Review current inventory allocation before cooking'):
                st.dataframe(pd.DataFrame(current_allocation),hide_index=True,use_container_width=True)
                st.caption('Only measured valid stock is deducted. Review ingredient equivalence and any additional purchases before confirming.')
            if st.session_state.last_nutrition is None or any(v is None for v in st.session_state.last_nutrition['per_serving'].values()):
                if st.button('Calculate / refresh recipe nutrition'):
                    st.session_state.last_nutrition=analyze(st.session_state.last_structured); st.rerun()
            if st.checkbox('Confirm I cooked the full recipe and want to deduct available measured ingredients',key='deduct_latest_'+rid):
                if st.button('Mark latest recipe as cooked'):
                    ledger, report=allocate(st.session_state.inventory,st.session_state.last_structured,date.today())
                    saved=rescued_from(st.session_state.inventory,report,date.today(),st.session_state.last_structured['title'])
                    st.session_state.rescued_log+=saved; st.session_state.last_rescued=saved
                    st.session_state.inventory=ledger; st.session_state.editor_version+=1; st.session_state.last_cooked=True
                    st.session_state.cooked.append(st.session_state.last_recipe); st.rerun()
        elif st.session_state.last_cooked:
            st.success('Cooked · measured pantry quantities updated. Unknown quantities were not deducted.')
            if st.session_state.last_rescued: st.success('Saved from waste: '+', '.join(x['Ingredient'] for x in st.session_state.last_rescued)+' (used before the date). See the running total in My Kitchen.')
    else:
        st.info('Add ingredients in My Kitchen, then generate your first meal here.')
    if st.session_state.refs:
        with st.expander('RAG evidence · retrieved RecipeNLG recipes'):
            for x in st.session_state.refs:
                st.write(f"**{x['recipe']['title']}** · ID {x['recipe']['id']} · score {x['score']:.2f}")
                st.caption('Matched: '+', '.join(x['matched'])+' | Missing: '+', '.join(x['missing']))
    with st.expander(f'Cooked history ({len(st.session_state.cooked)})'):
        for r in st.session_state.cooked: st.markdown(r); st.divider()
with chat_slot:
    for i,msg in enumerate(st.session_state.messages):
        with st.chat_message(msg['role']):
            st.markdown(msg['content'])
            if msg['role']=='assistant': save_controls(msg['content'],f'chat_{i}')
with book_tab:
    with st.container(key='personal_cookbook',border=True):
        st.markdown('<div class="cookbook-heading"><h1>Your Cookbook</h1><p>Good food. Great memories.</p></div>',unsafe_allow_html=True)
        book=st.session_state.cookbook
        a,b=st.columns(2)
        a.metric('Saved recipes',len(book)); b.metric('Favorites',sum(r['favorite'] for r in book))
        search=st.text_input('Search your cookbook',placeholder='Search by recipe name…')
        favorites=st.radio('Show recipes',['All recipes','♥ Favorites'],horizontal=True)
        visible=[r for r in book if search.casefold() in r['title'].casefold() and (favorites=='All recipes' or r['favorite'])]
        if not visible: st.info('No matching recipes. Save a recipe from the generator or assistant to start your cookbook.')
        for r in visible:
            rid=r['id']
            with st.container(border=True):
                a,b=st.columns([5,1]); a.subheader(r['title'])
                if b.button('♥' if r['favorite'] else '♡',key='heart_'+rid,help='Toggle favorite'):
                    r['favorite']=not r['favorite']; st.rerun()
                st.caption('Saved '+r['saved'])
                with st.expander('View recipe and notes'):
                    st.markdown(r['recipe'])
                    if r.get('structured'):
                        if st.button('Calculate nutrition',key='book_nut_'+rid):
                            st.session_state['book_nut_result_'+rid]=analyze(r['structured'])
                        if 'book_nut_result_'+rid in st.session_state: nutrition_panel(st.session_state['book_nut_result_'+rid],targets,'book_'+rid,r['structured']['servings'])
                    with st.form('edit_'+rid):
                        title=st.text_input('Recipe name',value=r['title'],max_chars=150)
                        notes=st.text_area('Personal cooking notes',value=r['notes'],max_chars=4000)
                        if st.form_submit_button('Save changes'):
                            r['title']=title.strip() or r['title']; r['notes']=notes; st.rerun()
                    if st.button('Mark as cooked',key='cooked_'+rid):
                        if r['recipe'] not in st.session_state.cooked: st.session_state.cooked.append(r['recipe'])
                        st.success('Added to cooked history.')
                    confirm=st.checkbox('Confirm removal',key='confirm_'+rid)
                    if st.button('Remove recipe',key='remove_'+rid,disabled=not confirm):
                        book.remove(r); st.rerun()
        st.divider()
        st.subheader('Keep your cookbook')
        st.caption('Export before closing the app. Import merges recipes without replacing existing entries. Reset session keeps your cookbook.')
        st.download_button('Download cookbook (JSON)',export_book(book),'mealplangpt-cookbook.json','application/json')
        readable='\n\n---\n\n'.join('# '+r['title']+'\n\n'+r['recipe']+'\n\nNotes: '+r['notes'] for r in book)
        st.download_button('Download readable cookbook',readable,'mealplangpt-cookbook.md','text/markdown')
        uploaded=st.file_uploader('Import a cookbook JSON file',type=['json'],key='book_import')
        if st.button('Import cookbook',disabled=uploaded is None):
            try:
                incoming=parse_book(uploaded.getvalue()); known={r['id'] for r in book}
                additions=[r for r in incoming if r['id'] not in known]
                if len(book)+len(additions)>MAX_RECIPES: raise ValueError('Cookbook limit is 200 recipes.')
                book.extend(additions); st.rerun()
            except (ValueError,TypeError,UnicodeError) as e: st.error(str(e))
        st.caption('Made with love, not waste.')
with metrics:
    m1,m2,m3,m4=st.columns(4)
    m1.metric('Available ingredients',len(pantry))
    m2.metric('Expiring soon (0–2 days)',sum(d is not None and 0<=d<=2 for d in pantry.values()))
    m3.metric('Saved from waste',len(st.session_state.rescued_log),help='Soon-to-expire items used in recipes you marked as cooked this session.')
    m4.metric('AI meal / chat responses',st.session_state.recipe_count)
st.markdown('<div class="meal-footer">MealPlanGPT · MIS 556 · Group 11 · Powered by RecipeNLG and AI</div>',unsafe_allow_html=True)
