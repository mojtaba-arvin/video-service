

    @unittest.skipUnless(
        os.environ.get("WORKFLOW_DATABASE_URL", "").startswith("postgresql"),
        "concurrent tenant cursor claims require PostgreSQL",
    )
    def test_concurrent_relays_rotate_across_tenants(self):
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
        now = datetime(2000, 1, 1, tzinfo=timezone.utc)
        run_id = str(uuid4())
        tenants = ["concurrent-a-" + run_id, "concurrent-b-" + run_id]
        job_tenants = {}
        with self.repository._session.begin() as session:
            for tenant in tenants:
                owner = self.make_owner_principal(
                    tenant=tenant, scopes=["video.jobs:create"]
                )
                job_id = self.create_owned_job(["concurrent"], owner)
                job_tenants[job_id] = tenant
                snapshot = self.repository.get_job_snapshot(job_id)
                for row_index in range(2):
                    outbox_id = str(uuid4())
                    session.add(OutboxRecord(
                        id=outbox_id,
                        job_id=job_id,
                        workflow_id=snapshot["workflow"]["id"],
                        event_type="WORKFLOW_PLAN_DISPATCH",
                        schema_version=1,
                        plan_version="1",
                        plan_fingerprint="a" * 64,
                        dedupe_key="concurrent-tenant-{}-{}".format(
                            tenant, row_index
                        ),
                        payload_json={"schema_version": 1},
                        state="PENDING",
                        attempts=0,
                        available_at=now - timedelta(seconds=1),
                        created_at=now,
                        updated_at=now,
                    ))

        barrier = threading.Barrier(2)

        def claim(relay_name):
            barrier.wait(timeout=5)
            return self.repository.claim_outbox_batch(
                relay_name, limit=1, now=now
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(claim, "concurrent-relay-a")
            second = executor.submit(claim, "concurrent-relay-b")
            first_batch = first.result(timeout=10)
            second_batch = second.result(timeout=10)

        self.assertEqual(len(first_batch), 1)
        self.assertEqual(len(second_batch), 1)
        self.assertNotEqual(first_batch[0]["id"], second_batch[0]["id"])
        observed_tenants = {
            job_tenants[first_batch[0]["job_id"]],
            job_tenants[second_batch[0]["job_id"]],
        }
        self.assertEqual(observed_tenants, set(tenants))

    def test_outbox_lease_starts_after_tenant_cursor_lock_wait(self):
        with self.repository._session.begin() as session:
            session.query(OutboxRecord).delete(synchronize_session=False)
        tenant = "cursor-lock-wait-" + str(uuid4())
        owner = self.make_owner_principal(
            tenant=tenant, scopes=["video.jobs:create"]
        )
        job_id = self.create_owned_job(["cursor-lock"], owner)
        snapshot = self.repository.get_job_snapshot(job_id)
        now = utcnow()
        outbox_id = str(uuid4())
        with self.repository._session.begin() as session:
            cursor = session.get(WorkflowTenantDispatchCursorRecord, tenant)
            if cursor is None:
                session.add(WorkflowTenantDispatchCursorRecord(
                    tenant_id=tenant, last_claimed_at=None, updated_at=now,
                ))
            else:
                cursor.last_claimed_at = None