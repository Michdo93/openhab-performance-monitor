from openhab import rule, Registry
from openhab.triggers import ItemCommandTrigger
from java.lang import System


@rule(name="Perf Stoppuhr Python", tags=["Performance"],
      triggers=[ItemCommandTrigger("Perf_Py")])
class PerfStoppuhr:
    def execute(self, module, input):
        start = System.nanoTime()
        geplant, nummer, arbeit = str(input["command"]).split(";")

        summe = 0
        for i in range(int(arbeit)):
            summe = (summe + i * 7) % 1000

        ende = System.nanoTime()
        Registry.getItem("Perf_Result").postUpdate(
            f"py;{nummer};{start - int(geplant)};{ende - start}")
