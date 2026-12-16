/* Save as a new, ordinary file in the user's library. This dialog never
   sends a file to a printer and never replaces an existing source. */
window.bindSliceProject = ({api,folders,snapshot,saved,ready}) => {
  const el=id=>document.getElementById(id);
  const dialog=el("saveProjectDialog"), open=el("sliceSaveProject"), submit=el("saveProjectConfirm");
  const name=el("saveProjectName"), target=el("saveProjectFolder"), status=el("saveProjectStatus");
  const close=el("saveProjectClose"), cancel=el("saveProjectCancel"), done=el("saveProjectDone");
  const form=el("saveProjectForm"), download=el("saveProjectDownload");
  el("saveCutProject").onclick=()=>open.click();
  function message(text,error=false) {
    status.hidden=!text;
    status.classList.toggle("error",error);
    status.textContent=text;
  }
  function busy(value) {
    name.disabled=target.disabled=close.disabled=cancel.disabled=submit.disabled=value;
    submit.textContent=value?"Gemmer…":"Gem projekt";
  }
  open.onclick=()=>{
    if (!ready() || dialog.open) return;
    try {
      const current=snapshot(false);
      const count=current.models.length, source=current.source;
      el("saveProjectCount").textContent=`${current.plates.length} ${current.plates.length===1?"plade":"plader"} · ${count} ${count===1?"model":"modeller"}`;
      target.replaceChildren(...folders().filter(f=>f.can_upload).map(f=>new Option(f.path,f.path)));
      if ([...target.options].some(o=>o.value===source?.folder_path)) target.value=source.folder_path;
      name.value=(source?.project_name || source?.filename || "Mit projekt").replace(/\.(?:stl|3mf)$/i,"").slice(0,170);
      submit.hidden=cancel.hidden=form.hidden=false;
      download.hidden=done.hidden=true;
      download.removeAttribute("href");
      busy(false);
      message(!target.value?"Der er ingen skrivbar mappe i biblioteket.":"",true);
      dialog.showModal();
      name.focus();
      name.select();
    } catch (e) {
      message(e.message,true);
      form.hidden=submit.hidden=cancel.hidden=download.hidden=true;
      done.hidden=false;
      el("saveProjectCount").textContent="";
      dialog.showModal();
    }
  };
  form.onsubmit=async e=>{
    e.preventDefault();
    if (submit.disabled || !ready()) return;
    try {
      busy(true);
      message("Gemmer plader, modeller og farver i biblioteket…");
      const {plates}=snapshot(true);
      const {item}=await api("/api/slice/projects",{method:"POST",
        body:{name:name.value,folder:target.value,plates}});
      saved(item,plates);
      submit.hidden=cancel.hidden=form.hidden=true;
      done.hidden=download.hidden=false;
      download.href=item.download_url;
      download.download=item.filename;
      message("Gemt i biblioteket\n"+item.folder_path+"/"+item.filename);
      done.focus();
    } catch (err) {
      message(err.message || "Kunne ikke gemme projektet.",true);
    } finally {busy(false);}
  };
  close.onclick=cancel.onclick=done.onclick=()=>dialog.close();
  dialog.oncancel=e=>{if(submit.disabled)e.preventDefault();};
  document.addEventListener("keydown",e=>{
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase()==="s" && !document.querySelector("dialog[open]") && ready()) {
      e.preventDefault();
      open.click();
    }
  });
};
