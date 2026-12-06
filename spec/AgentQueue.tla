----------------------------- MODULE AgentQueue -----------------------------
(***************************************************************************)
(* The lease, heartbeat, replay and outbox protocol of agentqueue for one  *)
(* job. It describes the same machine as check.py in this folder.          *)
(*                                                                         *)
(* NOT CHECKED. TLC has never been run on this file, so it may not even    *)
(* parse. The checked model is check.py. docs/HUMAN_STEPS.md says how to   *)
(* run TLC on it.                                                          *)
(*                                                                         *)
(* A worker process runs the job or dispatches one outbox entry, never     *)
(* both. It can be killed between any two actions, MaxCrashes times in     *)
(* total. A live worker can stall until its lease ends, MaxStalls times.   *)
(* The leases of a killed worker end for free.                             *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS
    Workers,       \* the worker processes
    Steps,         \* steps in the job, each emits one side effect
    MaxAttempts,
    MaxCrashes,
    MaxStalls,
    Dedupe,        \* the receiver applies each dedupe key once
    AtomicOutbox,  \* step result and outbox entry commit together
    PidCheck       \* SQLite: a dead process loses its job lease at once

VARIABLES
    jobState, token, leaseLive, attempts,  \* the job row
    saved,                                 \* number of saved steps
    outbox,                                \* state of each outbox entry
    applied,                               \* times the receiver applied each effect
    pc, tok, idx, held,                    \* per worker
    crashes, stalls

job == <<jobState, token, leaseLive, attempts>>
worker == <<pc, tok, idx, held>>
budget == <<crashes, stalls>>
vars == <<job, saved, outbox, applied, worker, budget>>

Effects == 1..Steps

Init ==
    /\ jobState = "queued"
    /\ token = 0
    /\ leaseLive = FALSE
    /\ attempts = 0
    /\ saved = 0
    /\ outbox = [e \in Effects |-> "none"]
    /\ applied = [e \in Effects |-> 0]
    /\ pc = [w \in Workers |-> "idle"]
    /\ tok = [w \in Workers |-> 0]
    /\ idx = [w \in Workers |-> 0]
    /\ held = [w \in Workers |-> FALSE]
    /\ crashes = 0
    /\ stalls = 0

HoldsJob(w) == pc[w] \in {"run", "body", "emit"}
Owns(w) == jobState = "running" /\ token = tok[w]
Holder == jobState = "running" /\ \E w \in Workers : HoldsJob(w) /\ tok[w] = token
Taken(e) == \E w \in Workers : pc[w] \in {"send", "mark"} /\ idx[w] = e /\ held[w]

Reset(w) ==
    /\ pc' = [pc EXCEPT ![w] = "idle"]
    /\ tok' = [tok EXCEPT ![w] = 0]
    /\ idx' = [idx EXCEPT ![w] = 0]
    /\ held' = [held EXCEPT ![w] = FALSE]

\* Claim the job. Replay starts after the saved steps.
Claim(w) ==
    /\ pc[w] = "idle"
    /\ jobState = "queued"
    /\ jobState' = "running"
    /\ attempts' = attempts + 1
    /\ token' = attempts + 1
    /\ leaseLive' = TRUE
    /\ pc' = [pc EXCEPT ![w] = "run"]
    /\ tok' = [tok EXCEPT ![w] = attempts + 1]
    /\ idx' = [idx EXCEPT ![w] = saved]
    /\ UNCHANGED <<saved, outbox, applied, held, budget>>

Recover(w) ==
    /\ pc[w] = "idle"
    /\ jobState = "running"
    /\ (~leaseLive) \/ (PidCheck /\ ~Holder)
    /\ jobState' = IF attempts < MaxAttempts THEN "queued" ELSE "dead"
    /\ token' = 0
    /\ leaseLive' = FALSE
    /\ UNCHANGED <<attempts, saved, outbox, applied, worker, budget>>

RunBody(w) ==
    /\ pc[w] = "run"
    /\ idx[w] < Steps
    /\ pc' = [pc EXCEPT ![w] = "body"]
    /\ UNCHANGED <<job, saved, outbox, applied, tok, idx, held, budget>>

Finish(w) ==
    /\ pc[w] = "run"
    /\ idx[w] = Steps
    /\ IF Owns(w)
       THEN /\ jobState' = "succeeded"
            /\ token' = 0
            /\ leaseLive' = FALSE
       ELSE UNCHANGED <<jobState, token, leaseLive>>
    /\ Reset(w)
    /\ UNCHANGED <<attempts, saved, outbox, applied, budget>>

\* Save a step. A worker that lost its lease gives up.
Save(w) ==
    /\ pc[w] = "body"
    /\ IF Owns(w)
       THEN /\ saved' = idx[w] + 1
            /\ leaseLive' = TRUE
            /\ IF AtomicOutbox
               THEN /\ outbox' = [outbox EXCEPT ![idx[w] + 1] = "pending"]
                    /\ pc' = [pc EXCEPT ![w] = "run"]
                    /\ idx' = [idx EXCEPT ![w] = idx[w] + 1]
               ELSE /\ pc' = [pc EXCEPT ![w] = "emit"]
                    /\ UNCHANGED <<outbox, idx>>
            /\ UNCHANGED <<tok, held>>
       ELSE /\ Reset(w)
            /\ UNCHANGED <<saved, outbox, leaseLive>>
    /\ UNCHANGED <<jobState, token, attempts, applied, budget>>

\* Only without AtomicOutbox.
Emit(w) ==
    /\ pc[w] = "emit"
    /\ outbox' = [outbox EXCEPT ![idx[w] + 1] = "pending"]
    /\ pc' = [pc EXCEPT ![w] = "run"]
    /\ idx' = [idx EXCEPT ![w] = idx[w] + 1]
    /\ UNCHANGED <<job, saved, applied, tok, held, budget>>

Take(w, e) ==
    /\ pc[w] = "idle"
    /\ outbox[e] = "pending"
    /\ ~Taken(e)
    /\ pc' = [pc EXCEPT ![w] = "send"]
    /\ idx' = [idx EXCEPT ![w] = e]
    /\ held' = [held EXCEPT ![w] = TRUE]
    /\ UNCHANGED <<job, saved, outbox, applied, tok, budget>>

Send(w) ==
    /\ pc[w] = "send"
    /\ applied' = IF Dedupe /\ applied[idx[w]] > 0
                  THEN applied
                  ELSE [applied EXCEPT ![idx[w]] = IF @ < 2 THEN @ + 1 ELSE 2]
    /\ pc' = [pc EXCEPT ![w] = "mark"]
    /\ UNCHANGED <<job, saved, outbox, tok, idx, held, budget>>

Mark(w) ==
    /\ pc[w] = "mark"
    /\ outbox' = [outbox EXCEPT ![idx[w]] = "sent"]
    /\ Reset(w)
    /\ UNCHANGED <<job, saved, applied, budget>>

\* The heartbeat.
Renew(w) ==
    /\ HoldsJob(w)
    /\ Owns(w)
    /\ ~leaseLive
    /\ leaseLive' = TRUE
    /\ UNCHANGED <<jobState, token, attempts, saved, outbox, applied, worker, budget>>

JobLeaseEnds ==
    /\ jobState = "running"
    /\ leaseLive
    /\ IF Holder
       THEN stalls < MaxStalls /\ stalls' = stalls + 1
       ELSE UNCHANGED stalls
    /\ leaseLive' = FALSE
    /\ UNCHANGED <<jobState, token, attempts, saved, outbox, applied, worker, crashes>>

SendLeaseEnds(w) ==
    /\ pc[w] \in {"send", "mark"}
    /\ held[w]
    /\ stalls < MaxStalls
    /\ stalls' = stalls + 1
    /\ held' = [held EXCEPT ![w] = FALSE]
    /\ UNCHANGED <<job, saved, outbox, applied, pc, tok, idx, crashes>>

\* Kill and restart.
Crash(w) ==
    /\ pc[w] # "idle"
    /\ crashes < MaxCrashes
    /\ crashes' = crashes + 1
    /\ Reset(w)
    /\ UNCHANGED <<job, saved, outbox, applied, stalls>>

Finished ==
    \/ jobState = "succeeded" /\ \A e \in Effects : outbox[e] = "sent"
    \/ jobState = "dead" /\ \A e \in Effects : e <= saved => outbox[e] = "sent"

Done == Finished /\ UNCHANGED vars

Next ==
    \/ \E w \in Workers :
        \/ Claim(w) \/ Recover(w) \/ RunBody(w) \/ Finish(w) \/ Save(w) \/ Emit(w)
        \/ Send(w) \/ Mark(w) \/ Renew(w) \/ SendLeaseEnds(w) \/ Crash(w)
        \/ \E e \in Effects : Take(w, e)
    \/ JobLeaseEnds
    \/ Done

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

-----------------------------------------------------------------------------
TypeOK ==
    /\ jobState \in {"queued", "running", "succeeded", "dead"}
    /\ attempts \in 0..MaxAttempts
    /\ saved \in 0..Steps
    /\ outbox \in [Effects -> {"none", "pending", "sent"}]
    /\ applied \in [Effects -> 0..2]
    /\ pc \in [Workers -> {"idle", "run", "body", "emit", "send", "mark"}]

NoDoubleEffect == \A e \in Effects : applied[e] <= 1

NoLostEffect ==
    \A e \in Effects :
        e <= saved =>
            \/ outbox[e] # "none"
            \/ \E w \in Workers : pc[w] = "emit" /\ idx[w] + 1 = e

SentMeansApplied == \A e \in Effects : outbox[e] = "sent" => applied[e] >= 1

SuccessHasEveryStep == jobState = "succeeded" => saved = Steps

HolderSeesSavedSteps ==
    \A w \in Workers : pc[w] \in {"run", "body"} /\ Owns(w) => idx[w] = saved

\* No lost job: it always ends, succeeded or dead, with every saved effect sent.
EventuallyFinished == <>Finished
=============================================================================
