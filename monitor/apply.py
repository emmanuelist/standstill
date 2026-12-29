"""Puts hold.rs into a tree of virtax: python3 apply.py TREE. Fails if the source is not as expected."""
import pathlib
import shutil
import sys

folder = pathlib.Path(sys.argv[1]) / "worker/vmm/src/vm"
file = folder / "vcpu.rs"
text = file.read_text()


def put(old, new):
    global text
    if text.count(old) != 1:
        sys.exit(f"expected once in vcpu.rs, found {text.count(old)} times:\n{old}")
    text = text.replace(old, new)


put("use super::Ending;\n", '#[path = "hold.rs"]\nmod hold;\n\nuse super::Ending;\n')
put("        Ok(Self {\n            gate,\n            running,\n",
    "        hold::listen(\n            running\n                .iter()\n"
    "                .map(|processor| processor.thread.as_pthread_t())\n                .collect(),\n        );\n"
    "        Ok(Self {\n            gate,\n            running,\n")
put('        Ok(other) => tracing::debug!(exit = ?other, "unhandled exit"),\n',
    "        Ok(VcpuExit::Debug(debug)) => {\n            let at = debug.pc;\n            hold::stopped(vcpu, at);\n        }\n"
    '        Ok(other) => tracing::debug!(exit = ?other, "unhandled exit"),\n')
put("        buses.psci.before_run(id, &vcpu);\n        match step(id, &mut vcpu, buses) {",
    "        buses.psci.before_run(id, &vcpu);\n        hold::before_run(id, &vcpu);\n        match step(id, &mut vcpu, buses) {")
file.write_text(text)
shutil.copy(pathlib.Path(__file__).parent / "hold.rs", folder / "hold.rs")
print("applied")
