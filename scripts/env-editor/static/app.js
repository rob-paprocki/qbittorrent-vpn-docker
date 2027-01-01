// Sign out. A browser has no button for that: it sends the login it was given
// until it closes. Signing in with another name makes it remember that one.
document.getElementById("sign-out")?.addEventListener("click", (e) => {
  const { url, home } = e.target.dataset;
  const ask = new XMLHttpRequest();
  ask.open("GET", url, true, "signed-out", "-");
  ask.onloadend = async () => {
    const page = await fetch(home).then((r) => r.text()).catch(() => "");
    if (page.includes('id="sign-out"')) {
      e.target.textContent = "Close the browser to sign out";
      e.target.disabled = true;
    } else {
      location.href = home;
    }
  };
  ask.send();
});
