/* Actual-date pickers in the original v11 calendar/dropdown style. No page-sized forms. */
(function (root) {
  "use strict";
  function day(value) { var p = value.split("-"); return new Date(+p[0], +p[1] - 1, +p[2]); }
  function iso(value) { return value.getFullYear() + "-" + ("0" + (value.getMonth()+1)).slice(-2) + "-" + ("0" + value.getDate()).slice(-2); }
  function add(value, n) { return new Date(value.getFullYear(), value.getMonth(), value.getDate()+n); }
  function monday(value) { return add(value, -((value.getDay()+6)%7)); }
  function valid(value) { return /^\d{4}-\d{2}-\d{2}$/.test(value) && iso(day(value)) === value; }
  function clean(url, scope) {
    var next = new URL(url, "http://localhost");
    ["job", "upload", "comp_run", "preview"].forEach(function (key) { next.searchParams.delete(key); });
    Array.from(next.searchParams.keys()).forEach(function (key) { if (key.indexOf("pick_") === 0) next.searchParams.delete(key); });
    if (scope) ["week", "period", "from", "to"].forEach(function (key) { next.searchParams.delete(key); });
    next.hash = ""; return next;
  }
  function relative(url) { return url.pathname + url.search; }
  function lookupURL(next, prefix, filters) {
    ["_from", "_to", "_search"].forEach(function (suffix) { next.searchParams.delete(prefix+suffix); });
    if (filters.start && filters.end && filters.start <= filters.end) {
      next.searchParams.set(prefix+"_from", filters.start); next.searchParams.set(prefix+"_to", filters.end);
    }
    if (filters.search.trim()) next.searchParams.set(prefix+"_search", filters.search.trim());
    return next;
  }
  function periodURL(url, id, filters) {
    var next = clean(url, true); next.searchParams.set("period", String(id));
    if (filters) lookupURL(next, "period", filters);
    return relative(next);
  }
  function rangeURL(url, first, last, periods, filters) {
    if (!valid(first) || !valid(last)) throw new Error("Invalid date range");
    var start = first < last ? first : last, end = first < last ? last : first;
    var exact = (periods || []).filter(function (p) { return p.start === start && p.end === end; });
    if (exact.length === 1) return periodURL(url, exact[0].id, filters);
    var next = clean(url, true); next.searchParams.set("from", start); next.searchParams.set("to", end); if (filters) lookupURL(next, "period", filters); return relative(next);
  }
  function baselineURL(url, id, filters) {
    var next = clean(url, false); next.searchParams.set("comparable", String(id));
    return relative(lookupURL(next, "comp", filters));
  }
  function parseDate(text) {
    var parts = String(text).trim().match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$/);
    if (!parts) return null;
    var value = parts[1]+"-"+("0"+parts[2]).slice(-2)+"-"+("0"+parts[3]).slice(-2);
    return valid(value) ? value : null;
  }
  function chooseFilterDate(filters, bound, value) {
    if ((bound !== "start" && bound !== "end") || !valid(value)) throw new Error("Invalid date selection");
    var next = Object.assign({}, filters); next[bound] = value; return next;
  }
  function matchingPeriods(periods, value) { return periods.filter(function (p) { return p.start <= value && p.end >= value; }); }
  function filterGroups(groups, filters) {
    var search = filters.search.trim().toLowerCase();
    return groups.filter(function (g) { return (!filters.start || g.end >= filters.start) && (!filters.end || g.start <= filters.end) &&
      (!filters.start || !filters.end || filters.start <= filters.end) && (!search || g.label.toLowerCase().indexOf(search) !== -1); });
  }
  function monthRows(year, month) {
    var first = new Date(year,month,1), last = new Date(year,month+1,0), rows = [];
    for (var start = monday(first); start <= last; start=add(start,7)) {
      var dates = []; for (var i=0;i<7;i+=1) dates.push(iso(add(start,i)));
      rows.push({days:dates});
    }
    return rows;
  }
  function weekLabel(days, labels) {
    return (labels || {})[days[0]] || "—";
  }
  function legacyStart(value, anchor, weeks) {
    var start = monday(day(value)), offset = Math.round((start-day(anchor))/864e5/7), remainder=((offset%weeks)+weeks)%weeks;
    return iso(add(start,-7*remainder));
  }
  var api = {periodURL:periodURL,rangeURL:rangeURL,baselineURL:baselineURL,matchingPeriods:matchingPeriods,filterGroups:filterGroups,monthRows:monthRows,weekLabel:weekLabel,legacyStart:legacyStart,parseDate:parseDate,chooseFilterDate:chooseFilterDate};
  if (typeof module !== "undefined" && module.exports) module.exports=api;
  if (typeof document === "undefined") return;
  var t = root.gettext || function (text) { return text; };
  function el(tag, className, text) { var node=document.createElement(tag); if(className)node.className=className; if(text!==undefined)node.textContent=text;return node; }
  // Both current and comparable selectors use the same fields, filtering and calendar controller.
  document.querySelectorAll("[data-offer-picker]").forEach(function (pick) {
    var kind=pick.dataset.offerPicker, single=pick.dataset.popSingle==="true";
    var panel=pick.querySelector("[data-unified-picker-panel]"), search=panel.querySelector("[data-picker-search]");
    var fields=panel.querySelector("[data-picker-date-fields]"), calendar=fields.querySelector("[data-bound-calendar]");
    var inputs={start:fields.querySelector('[data-date-input="start"]'),end:fields.querySelector('[data-date-input="end"]')};
    var triggers={start:fields.querySelector('[data-calendar-trigger="start"]'),end:fields.querySelector('[data-calendar-trigger="end"]')};
    var dataNode=document.getElementById("period-picker-data"), config=dataNode?JSON.parse(dataNode.textContent):{};
    var filters={start:inputs.start.dataset.iso||"",end:inputs.end.dataset.iso||"",search:search.value};
    var options=Array.from(panel.querySelectorAll("[data-picker-option]")), empty=panel.querySelector("[data-picker-empty]");
    var groups=options.map(function(node){return {id:node.dataset.pickerOption,start:node.dataset.start,end:node.dataset.end,label:node.textContent};});
    var rangeAction=panel.querySelector("[data-view-range]"), active=null, shown=day(config.start||iso(new Date()));
    var months=[t("January"),t("February"),t("March"),t("April"),t("May"),t("June"),t("July"),t("August"),t("September"),t("October"),t("November"),t("December")];

    function filterOptions() {
      filters.search=search.value;
      var visible=new Set(filterGroups(groups,filters).map(function(g){return String(g.id);}));
      options.forEach(function(node){
        node.hidden=!visible.has(node.dataset.pickerOption);
        node.href=kind==="current"?periodURL(root.location.href,node.dataset.pickerOption,filters):baselineURL(root.location.href,node.dataset.pickerOption,filters);
      });
      empty.hidden=visible.size!==0;
      if(rangeAction){
        var ready=!!filters.start&&!!filters.end&&filters.start<=filters.end;
        rangeAction.hidden=!ready;
        if(ready)rangeAction.href=rangeURL(root.location.href,filters.start,filters.end,config.periods||[],filters);
      }
    }
    function closeCalendar(restoreFocus) {
      var previous=active;calendar.hidden=true;active=null;
      Object.keys(inputs).forEach(function(bound){inputs[bound].setAttribute("aria-expanded","false");});
      if(restoreFocus&&previous)triggers[previous].focus();
    }
    function chooseDate(value) {
      if(!active)return;
      var bound=active;
      filters=chooseFilterDate(filters,bound,value);
      inputs[bound].value=value.replace(/-/g,"/");inputs[bound].dataset.iso=value;
      inputs[bound].setAttribute("aria-invalid","false");
      // Selecting a date only filters the list. It never navigates or chooses a period.
      filterOptions();closeCalendar(true);
    }
    function drawCalendar() {
      calendar.textContent="";
      var head=el("div","cal-head");
      [["«",-12,t("Previous year")],["‹",-1,t("Previous month")],[null,0,null],["›",1,t("Next month")],["»",12,t("Next year")]].forEach(function(item){
        if(item[0]===null){
          var title=t("%(month)s %(year)s").replace("%(month)s",months[shown.getMonth()]).replace("%(year)s",String(shown.getFullYear()));
          head.appendChild(el("b","",title));return;
        }
        var button=el("button","",item[0]);button.type="button";button.title=item[2];button.setAttribute("aria-label",item[2]);
        button.addEventListener("click",function(){shown=new Date(shown.getFullYear(),shown.getMonth()+item[1],1);drawCalendar();});head.appendChild(button);
      });
      calendar.appendChild(head);
      var names=el("div","cal-row days");
      [t("Wk"),t("Mo"),t("Tu"),t("We"),t("Th"),t("Fr"),t("Sa"),t("Su")].forEach(function(name){names.appendChild(el("span","",name));});
      calendar.appendChild(names);
      monthRows(shown.getFullYear(),shown.getMonth()).forEach(function(week){
        var row=el("div","cal-row");
        row.appendChild(el("span","wk",weekLabel(week.days,config.businessWeeks)));
        week.days.forEach(function(value){
          var d=day(value),cell=el("button","cal-day",String(d.getDate()));
          cell.type="button";cell.dataset.date=value;cell.title=value;cell.setAttribute("aria-label",value);
          if(d.getMonth()!==shown.getMonth())cell.classList.add("other");
          if((filters.start&&filters.end&&value>=filters.start&&value<=filters.end)||value===filters[active])cell.classList.add("selected");
          if(value===(config.today||iso(new Date())))cell.classList.add("today");
          cell.addEventListener("click",function(){chooseDate(value);});row.appendChild(cell);
        });
        calendar.appendChild(row);
      });
    }
    function openCalendar(bound) {
      active=bound;
      var value=filters[bound]||filters.start||filters.end||config.start||iso(new Date());
      shown=day(value);shown.setDate(1);
      calendar.dataset.activeBound=bound;calendar.hidden=false;
      Object.keys(inputs).forEach(function(key){inputs[key].setAttribute("aria-expanded",key===bound?"true":"false");});
      drawCalendar();
    }
    function readInput(bound,format,redraw) {
      var input=inputs[bound],text=input.value.trim(),value=parseDate(text),previous=filters[bound];
      if(text&&!value){input.setAttribute("aria-invalid","true");return;}
      input.setAttribute("aria-invalid","false");filters[bound]=value||"";input.dataset.iso=value||"";
      if(format&&value)input.value=value.replace(/-/g,"/");
      filterOptions();
      if(!calendar.hidden&&redraw!==false&&previous!==filters[bound])drawCalendar();
    }
    Object.keys(inputs).forEach(function(bound){
      inputs[bound].addEventListener("focus",function(){openCalendar(bound);});
      inputs[bound].addEventListener("click",function(){openCalendar(bound);});
      inputs[bound].addEventListener("input",function(){readInput(bound,false);});
      inputs[bound].addEventListener("change",function(){readInput(bound,true,false);});
      inputs[bound].addEventListener("blur",function(){readInput(bound,true,false);});
      inputs[bound].addEventListener("keydown",function(event){if(event.key==="Enter"){event.preventDefault();readInput(bound,true);closeCalendar(false);}});
      triggers[bound].addEventListener("click",function(){if(!calendar.hidden&&active===bound)closeCalendar(false);else openCalendar(bound);});
    });
    search.addEventListener("input",filterOptions);
    pick.addEventListener("toggle",function(){
      if(!pick.open){closeCalendar(false);return;}
      var rect=pick.getBoundingClientRect();panel.classList.toggle("left",rect.left+rect.width/2<document.documentElement.clientWidth/2);
    });
    pick.addEventListener("keydown",function(event){
      if(event.key!=="Escape")return;
      event.preventDefault();event.stopPropagation();
      if(!calendar.hidden)closeCalendar(true);else{pick.open=false;pick.querySelector("summary").focus();}
    });
    document.addEventListener("click",function(event){
      var path=event.composedPath();
      if(!pick.open)return;
      if(path.indexOf(pick)===-1){pick.open=false;closeCalendar(false);}
      else if(!calendar.hidden&&path.indexOf(fields)===-1)closeCalendar(false);
    });
    filterOptions();
  });
})(typeof window !== "undefined" ? window : globalThis);
