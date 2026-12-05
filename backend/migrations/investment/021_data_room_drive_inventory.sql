-- Reviewed inventory from Citizen Digital Drive, 5 December 2026.
-- Restricted files remain unpublished until Drive permissions are verified.
INSERT INTO data_room_documents
 (category_id,document_name,document_group,file_url,source_file_id,file_size,
  version,status,visibility,is_current,description)
VALUES
 (3,'Historical pitch deck — August 2026','historical_pitch_deck',
  'https://drive.google.com/file/d/1AoD6b83BGID4KmDvFf2m8Ex8gGyL-bBi/view',
  '1AoD6b83BGID4KmDvFf2m8Ex8gGyL-bBi',3203897,'2026.08','active','investor',true,
  'Historical edition. A newer pitch deck is being reviewed.'),
 (3,'Investor pitch deck','pitch_deck',
  'https://drive.google.com/file/d/1FhYO3qRkZF6fEkwRTtqmQZ90bSvwXCum/view',
  '1FhYO3qRkZF6fEkwRTtqmQZ90bSvwXCum',2339186,'2.2','review','investor',false,
  'Current investor pitch; Drive sharing must be confirmed before publication.'),
 (3,'Investment memorandum','investment_memorandum',
  'https://drive.google.com/file/d/1CZYpHEG8Jp5wPnRH41ETClqLzy26KfkV/view',
  '1CZYpHEG8Jp5wPnRH41ETClqLzy26KfkV',21898078,'3.4','review','investor',false,
  'Current illustrated edition; Drive sharing must be confirmed.'),
 (3,'Investment memorandum','investment_memorandum',
  'https://drive.google.com/file/d/1QFeR0MqnDQGvuhvqNo1F-lNhD5EaHyRw/view',
  '1QFeR0MqnDQGvuhvqNo1F-lNhD5EaHyRw',33647017,'3.3','review','investor',false,
  'Earlier version retained for version history.'),
 (3,'Investment memorandum','investment_memorandum',
  'https://drive.google.com/file/d/1-pcHzxxiOJ-XQXN4ARiXCm-to_fcN7iA/view',
  '1-pcHzxxiOJ-XQXN4ARiXCm-to_fcN7iA',22066152,'3.2','review','investor',false,
  'Earlier version retained for version history.'),
 (3,'Strategic investment teaser','investment_teaser',
  'https://drive.google.com/file/d/1OdTi3FTU2k-Ixmwh0MpOC3j_4dn3_OwZ/view',
  '1OdTi3FTU2k-Ixmwh0MpOC3j_4dn3_OwZ',25133948,'3.0','review','investor',false,
  'Drive sharing must be confirmed before publication.'),
 (3,'Investment transaction guide','investment_transaction_guide',
  'https://drive.google.com/file/d/1puxOTnYh5Fhu7cjrDk_4IpBt2yuUFkp-/view',
  '1puxOTnYh5Fhu7cjrDk_4IpBt2yuUFkp-',32010741,'3.0','review','investor',false,
  'Drive sharing must be confirmed before publication.'),
 (3,'Investor publication index','investor_publication_index',
  'https://drive.google.com/file/d/1-gCUs8k8XKi95WXc4X_ePb3K5vt5yHN_/view',
  '1-gCUs8k8XKi95WXc4X_ePb3K5vt5yHN_',81085,'1.1','review','investor',false,
  'Drive sharing must be confirmed before publication.')
ON CONFLICT (source_file_id) DO NOTHING;
