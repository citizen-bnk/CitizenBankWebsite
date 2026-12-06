-- Read-only OneDrive links were reviewed and created on 6 December 2026.
-- Only the investor pitch editions are published; the other files stay in review.
UPDATE data_room_documents
SET file_url='https://citizenpayenterprise-my.sharepoint.com/:b:/g/personal/pule_citizenpay_co_za/IQDQBiahxwRMR5hVZXOt_OF1AVLzB76e8C4ifUsbPD0XdW8',
    source_file_id='onedrive:017I44Y7GQAYTKDRYEJRDZQVLFOOW7ZYLV',
    status='active',is_current=false,
    description='Earlier November 2026 investor pitch. Superseded by edition 3.0.',
    updated_at=now()
WHERE source_file_id='1FhYO3qRkZF6fEkwRTtqmQZ90bSvwXCum' AND status='review';

UPDATE data_room_documents SET is_current=false,updated_at=now()
WHERE document_group='pitch_deck' AND is_current=true;

UPDATE data_room_documents
SET file_url='https://citizenpayenterprise-my.sharepoint.com/:b:/g/personal/pule_citizenpay_co_za/IQCuNLkdT1R_RLk7GG722feYAbn6F6CkWHo6hQn3XDQYjZk',
    source_file_id='onedrive:017I44Y7FOGS4R2T2UP5CLSOYYN33NT54Y',
    status='active',is_current=true,
    description='Current December 2026 investor pitch. Citizen Digital LTD is a proposed bank and is not yet licensed.',
    updated_at=now()
WHERE source_file_id='1H4KOMmAsZf3a5LIdM50zvSrMoXmp-zlm' AND status='review';
