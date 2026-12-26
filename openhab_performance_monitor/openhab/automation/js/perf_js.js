const System = Java.type('java.lang.System');

rules.when().item('Perf_Js').receivedCommand().then((event) => {
  const start = System.nanoTime();
  const [geplant, id, arbeit] = event.receivedCommand.split(';');

  let summe = 0;
  for (let i = 0; i < Number(arbeit); i++) {
    summe = (summe + i * 7) % 1000;
  }

  const ende = System.nanoTime();
  items.Perf_Result.postUpdate(`js;${id};${start - Number(geplant)};${ende - start}`);
}).build('Perf Stoppuhr JS', 'Misst Wartezeit und Laufzeit',
  ['Performance'], 'perf-stoppuhr-js');
