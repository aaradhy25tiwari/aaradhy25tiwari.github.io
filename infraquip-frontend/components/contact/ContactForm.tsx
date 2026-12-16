"use client";

import { useState } from "react";
import { CheckCircle2, Loader2, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import apiClient, { extractApiErrorMessage } from "@/lib/api/client";

type ContactTopic = "general" | "support" | "marketing" | "sales" | "partnership";

const TOPIC_OPTIONS: { value: ContactTopic; label: string }[] = [
  { value: "general", label: "General Information (info@infraquip.in)" },
  { value: "support", label: "Account & Platform Support (info@infraquip.in)" },
  { value: "sales", label: "Equipment Rentals & Sales (info@infraquip.in)" },
  { value: "marketing", label: "Marketing & Media (marketing@infraquip.in)" },
  { value: "partnership", label: "Business Partnerships (marketing@infraquip.in)" },
];

export function ContactForm() {
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [topic, setTopic] = useState<ContactTopic>("general");
  const [subject, setSubject] = useState("");
  const [message, setMessage] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successInfo, setSuccessInfo] = useState<{ routedTo: string; message: string } | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMsg(null);
    setSubmitting(true);
    try {
      const res = await apiClient.post<{ success: boolean; routed_to: string; message: string }>(
        "/contact",
        {
          full_name: fullName.trim(),
          email: email.trim(),
          phone: phone.trim() || undefined,
          topic,
          subject: subject.trim(),
          message: message.trim(),
        }
      );
      setSuccessInfo({
        routedTo: res.data.routed_to,
        message: res.data.message,
      });
      setSubject("");
      setMessage("");
    } catch (err) {
      setErrorMsg(extractApiErrorMessage(err, "Failed to send your message. Please try again."));
    } finally {
      setSubmitting(false);
    }
  };

  if (successInfo) {
    return (
      <div className="rounded-3xl border border-emerald-500/30 bg-card p-8 text-center space-y-4 shadow-sm">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-emerald-500/10 text-emerald-500">
          <CheckCircle2 className="h-6 w-6" />
        </div>
        <h2 className="text-xl font-bold text-foreground">Message Sent Successfully</h2>
        <p className="text-sm text-muted-foreground max-w-lg mx-auto">{successInfo.message}</p>
        <Button
          type="button"
          variant="outline"
          className="rounded-xl"
          onClick={() => setSuccessInfo(null)}
        >
          Send Another Message
        </Button>
      </div>
    );
  }

  return (
    <div className="rounded-3xl border border-border bg-card p-6 sm:p-8 space-y-6 shadow-sm">
      <div className="space-y-1">
        <h2 className="text-xl sm:text-2xl font-bold text-foreground">Send an Information Inquiry</h2>
        <p className="text-sm text-muted-foreground">
          Write directly to our operations or marketing desk and receive an instant confirmation email.
        </p>
      </div>

      {errorMsg && (
        <div
          role="alert"
          className="rounded-xl border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive"
        >
          {errorMsg}
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label htmlFor="contact-name" className="text-sm font-medium text-foreground">
              Full Name *
            </label>
            <input
              id="contact-name"
              type="text"
              required
              minLength={2}
              maxLength={150}
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              placeholder="Rajesh Sharma"
              className="w-full rounded-xl border border-border bg-background px-4 py-2.5 text-sm outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary"
            />
          </div>
          <div className="space-y-1.5">
            <label htmlFor="contact-email" className="text-sm font-medium text-foreground">
              Email Address *
            </label>
            <input
              id="contact-email"
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@company.in"
              className="w-full rounded-xl border border-border bg-background px-4 py-2.5 text-sm outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary"
            />
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label htmlFor="contact-phone" className="text-sm font-medium text-foreground">
              Phone Number (Optional)
            </label>
            <input
              id="contact-phone"
              type="tel"
              maxLength={25}
              value={phone}
              onChange={(e) => setPhone(e.target.value)}
              placeholder="+91 98765 43210"
              className="w-full rounded-xl border border-border bg-background px-4 py-2.5 text-sm outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary"
            />
          </div>
          <div className="space-y-1.5">
            <label htmlFor="contact-topic" className="text-sm font-medium text-foreground">
              Department *
            </label>
            <select
              id="contact-topic"
              value={topic}
              onChange={(e) => setTopic(e.target.value as ContactTopic)}
              className="w-full rounded-xl border border-border bg-background px-4 py-2.5 text-sm outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary"
            >
              {TOPIC_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>

        <div className="space-y-1.5">
          <label htmlFor="contact-subject" className="text-sm font-medium text-foreground">
            Subject *
          </label>
          <input
            id="contact-subject"
            type="text"
            required
            minLength={3}
            maxLength={200}
            value={subject}
            onChange={(e) => setSubject(e.target.value)}
            placeholder="Inquiry about equipment onboarding / fleet partnership"
            className="w-full rounded-xl border border-border bg-background px-4 py-2.5 text-sm outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary"
          />
        </div>

        <div className="space-y-1.5">
          <label htmlFor="contact-message" className="text-sm font-medium text-foreground">
            Message *
          </label>
          <textarea
            id="contact-message"
            rows={4}
            required
            minLength={10}
            maxLength={5000}
            value={message}
            onChange={(e) => setMessage(e.target.value)}
            placeholder="Share your requirements or question in detail..."
            className="w-full rounded-xl border border-border bg-background px-4 py-2.5 text-sm outline-none focus:ring-2 focus:ring-primary/20 focus:border-primary resize-y"
          />
        </div>

        <Button
          type="submit"
          disabled={submitting}
          size="lg"
          className="rounded-xl bg-amber-500 hover:bg-amber-600 text-slate-950 font-bold gap-2"
        >
          {submitting ? (
            <>
              <Loader2 className="h-4 w-4 animate-spin" />
              Sending Email...
            </>
          ) : (
            <>
              <Send className="h-4 w-4" />
              Send Message
            </>
          )}
        </Button>
      </form>
    </div>
  );
}
