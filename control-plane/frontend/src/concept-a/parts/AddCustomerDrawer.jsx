// Add a customer (admins only): POST /api/clients { name }.
import { useEffect, useState } from "react";
import { Building2, Check, Loader2 } from "lucide-react";
import { Drawer, Button, Field, inputCls } from "../kit.jsx";
import { post } from "../../api/client.js";
import { useLive } from "../../api/live.jsx";
import { Banner } from "../liveKit.jsx";

export default function AddCustomerDrawer({ open, onClose, onAdded }) {
  const { refresh } = useLive();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  useEffect(() => {
    if (open) { setName(""); setErr(""); setBusy(false); }
  }, [open]);

  const submit = async (ev) => {
    ev?.preventDefault();
    setBusy(true); setErr("");
    try {
      const created = await post("/api/clients", { name: name.trim() });
      await refresh();
      onAdded?.(created);
      onClose();
    } catch (e) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Drawer open={open} onClose={onClose} width={460} eyebrow="Customers" title="Add customer"
      footer={
        <>
          <Button variant="ghost" className="ml-auto" onClick={onClose}>Cancel</Button>
          <Button variant="primary" icon={busy ? Loader2 : Check} disabled={busy || !name.trim()} onClick={submit}>
            {busy ? "Adding…" : "Add customer"}
          </Button>
        </>
      }>
      <form onSubmit={submit} className="space-y-4">
        {err && <Banner tone="error">{err}</Banner>}
        <Field label="Customer name" hint="Up to 80 characters. Environments and servers are added afterwards.">
          <div className="relative">
            <Building2 className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted/70" />
            <input className={inputCls + " pl-9"} value={name} onChange={(e) => setName(e.target.value)}
              placeholder="Acme Corp" maxLength={80} autoFocus />
          </div>
        </Field>
      </form>
    </Drawer>
  );
}
