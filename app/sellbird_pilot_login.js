"use strict";
const form=document.querySelector("form");
form.addEventListener("submit",async event=>{
  event.preventDefault();
  const button=form.querySelector("button"), note=document.getElementById("note");
  button.disabled=true;
  note.textContent="";
  try{
    const r=await fetch("/api/login",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify(Object.fromEntries(new FormData(form))),cache:"no-store",mode:"same-origin"});
    const result=await r.json();
    if(r.ok&&result.ok){
      form.reset();
      localStorage.setItem("kpi-session-changed",String(Date.now()));
      location.replace("/sellbird/#companies");
      return;
    }
    note.textContent=result.error||"Проверьте логин и пароль.";
  }catch{note.textContent="Стенд не отвечает. Повторите вход позже."}
  finally{button.disabled=false}
});
