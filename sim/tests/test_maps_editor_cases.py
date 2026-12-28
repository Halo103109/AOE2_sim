"""Opt-in published editor experiments. Neither the maps nor their scripts live in the repo."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from math import floor
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from sim import Order, converted
from sim.economy import _queue, audit, unlocked
from sim.maps.binary import read_binary
from sim.maps.metrics import _diff, compare_scenarios, measure
from sim.maps.projection import Issues, key, project
from sim.maps.rms import generate
from sim.maps.rms_areas import ActorAreas
from sim.maps.rms_parser import Reader
from sim.maps.setup import create


# Community test files from the revision in docs/maps-validation.md. No network access.
HASHES = {
    "cl1-default_1000_n2":
        "6ccc13031cccd7b49388ebaf40cb2eefe2cc6431068c907c83aa571b2b8a65a0",
    "cl1-default_1001_n2":
        "90b7b66fcc0194ce5d3507935096aeda221f210bb8176902ada27d2744ceeda6",
    "cl1-default_1001_n2_size-168":
        "d6be2562e9423c77d9e63c4a945f0d8d556fa514a6067017470205d44acd9ed4",
    "cl1-default_1001_n2_size-200":
        "c499157683f26dba529e85acd2bec4df7363bec69965200952d4c2c376e619f4",
    "el5-players_1000_n2":
        "a5630e6c15507cd6c6776841bb77bdf632465c9e6b2092b37b0d8778682223c2",
    "el5-players_1001_n2":
        "233d8780843fa1b52e2315da2a493f9c816eb139a291fb03c7b2cac4b30ea1e6",
    "go3-small_1000_n2_size-144":
        "f3261867d86b1ecc222a8dfd7ec6fc7b5de371d71e8cb1a0bc051beb103c274a",
    "c1-conf_1000_n2":
        "a70833cd507ad6f0fc1ac257edbf5cabec17f873ec1239a78a08a3511105bb18",
    "c1-conf_1001_n2":
        "d007086c96ecd5e712e66269bcceb0ca5ee8f03137d87306002015d43de8992b",
    "c1-conf_1002_n2":
        "fc4bc3be356af435102c4c51474397842a7f647c6874435538635124dd65f218",
    "c1-conf_1003_n2":
        "b7d58caabf98fa340ca887dcdb5f25ccb562d5765d2d1c238980db3f4d8d10de",
    "c1-conf_1004_n2":
        "4778e0961c6b4c0cadf29bb8225826341b7a14295db8f0af60fbdcf3de78d113",
    "c1-conf_1005_n2":
        "d87b1e82d73e7ff05388dc9d9dcece5b9334e286f3d74def0a178f3350a300d5",
    "c2-conf-circ_1002_n2":
        "cdf8e6f608a24a56abfb8e0ca4d03538dea20d6f56edf797f96427aa710eea9b",
    "c2-conf-circ_1003_n2":
        "558bf1cdc0c9debd1356e74dedc1f34580c771791e5ba3c1e5e17d181001c036",
    "c2-conf-circ_1004_n2":
        "a7da00ffdb518ed354b886e35b9d7f75b1f29eb2d14ba1bbc51f3ba47f78a886",
    "c2-conf-circ_1005_n2":
        "429f5d330d649f82ffb86e4b091fa2d606cca06e6c3425e7e60333d4b1f42b87",
    "c3-conf100_1000_n2":
        "0515a5b14508adc6eee22684f83657827840f40c09b01ddd07a81f20208b9cdb",
    "c3-conf100_1001_n2":
        "9026cfddd9b7c0a4d5de13747279837616fe2ea8e509d45bbd72ce004cdba913",
    "c4-desert_1002_n2":
        "5196fe50d0a1f656b2bb1217097781ad8e3ad17f74db336421a545ca7bd71f4e",
    "c4-water_1001_n2":
        "30cb6b50dd37a3e43103f589a373d62d1ad19c0f50e5cee037b693b929dbc187",
    "c4-water_1002_n2":
        "90d24d058333e56d275e6eeb3ed31423845425b836fa266549cd07ab7c668c6c",
    "e4-hillwater_1000_n2":
        "0243087ae541d4d9d8091ebaf892fedcbbdeefdb85b047004c62d3f07e78edcf",
    "e4-hillwater_1001_n2":
        "ca17a6a77f3dee2be3b05f83a2f161c820536cddc9410b6a79a9be857f025d2c",
    "e5-coast_1000_n2":
        "96941d495a653aa916f24ba928f73a4883329dff525995b4289c8e8436224388",
    "e5-coast_1001_n2":
        "c915cacb2d2799329e320e379a8f705f9235685f7996b1c3c951bafc0781d26c",
    "gt1-beachfirst_1000_n2":
        "9d5fcaa0753f3beb8ce0c8f7f0eb1f0e0a5d3d824a18b856692ecf14029d6688",
    "gt1-beachfirst_1001_n2":
        "3cafb62cf74bc532884183d28c481e8e0b350bd37567579988e8d45538d7692d",
    "gt2-flatwater_1000_n2":
        "03bb8d61f39ce901bed9bdfffd03df6aefa1696be149ad6b58798be94ec5ed4a",
    "gt2-flatwater_1001_n2":
        "c95f77dcb84bb7a1048f18a10e07855039db5048b3d4baeefab926722a2c6183",
    "gt5-beachmark_1000_n2":
        "8654567d91bca5484cc31f17281fa298da6dc49a355d451e255e951df25299eb",
    "gt5-beachmark_1001_n2":
        "b45d65a8ad74603ee6402f32aac125e4470246068c298f704be893b54fdd2d59",
    "lh1-heights_1000_n2":
        "a920891234c182292ac89209dfbeb130b9e3f0b766bc39eebe1ea6c7646b45d2",
    "lh1-heights_1001_n2":
        "f6d85fb0cc8a57b8a5640257373172d4876fbb220564542983bddd698d7da039",
    "p2-border_1000":
        "a8efd247279db21053e0a89fc68ad62f16b1519140dd2976a8ed24808c2c52df",
    "p2-border_1001":
        "a7352b599d645c799d2ee374e0c58ba97bafc928e9ba4e21be9206936010926d",
    "t7-water_1000_n2":
        "80b17f94f126236feda06caad88c56dd9c71509b3e627589de330f000be692af",
    "t7-water_1001_n2":
        "9b99bd61fab1ec7efd87d843d8149057d96dc2e15484b16a795bad0f8f4e79a9",
    "wc1-water_1000_n2":
        "84c9db251c99f5d8a9480ad28cf0c2577a32dc2f644fac0d83a425983aba67f7",
    "wc1-water_1001_n2":
        "c069e38bcb0c18dd72fc8d34b21040c7959573e2995984dce464f1013208615a",
    "p4-players_1000_n4":
        "6bf9954a241d47e80b49dbd5046a547e65cf9aff1192357cfee824d5de19d612",
    "p4-players_1000_n4r":
        "ce061f6acfb3ccb1a77e463d8a6e25f389a88d78582cea35ea20a17d7608b94b",
    "p4-players_1000_n5t11022":
        "8bb7c19e9401b13769b99f1650c7f2abc877c94ee06b4c547e4c1d1e803829d8",
    "c9-foundation_1004_n2-brit":
        "4da00599fa6a54b134b42e1b1fd200ba23fcccdc2780d17e03b5ac9b93a031fe",
    "c9-foundation_1005_n2-brit":
        "411ea566b70838b96443fc8f892c6cfa9457a46bd731f3e3eeda19999dca6f9c",
    "ck-b1-villroute_1009_n2-brit":
        "4a156a8dc08cefdd680188c18eaa6c9eb5bccbb9a2efbc10cfe7b533719c70bc",
    "ck-b1-villroute_1010_n2-brit":
        "8eecf8cf34faf9cf977453a0e44de8c414ee0413a07b6c8c8d7a8dad83e3f62c",
    "cm-q3-fractions_1013_n2-brit":
        "7fe3cb3d3f5cf7932232b4f00a40077851d2de70ac71a183ec124c998fdabaa0",
    "cm-q3-fractions_1014_n2-brit":
        "35dcd16ea04098261c62bc685d2e829eddc5845ec156133b183550abfbb3d3f6",
    "cm-w5-actorarea_1013_n2-brit":
        "07d569ebb6338d19ee38258bcbab10f63140092ddd8470985d52c57467e00dc1",
    "cm-w5-actorarea_1014_n2-brit":
        "dc0d95329a891bd5248479bc0853406eb4f04d6aa6950786ff6e2f7687ba921a",
    "cn1-path_1000_n2":
        "d5362c4d3f3b7730431185d2e4eb8abf871734ace64876265df7b6e36c19cdf8",
    "cn1-path_1001_n2":
        "3f081b83f7eda3fdd757908b0746c43a32ceeb172a84c9ea0b925856656d14e8",
    "cn2-size_1000_n2":
        "9507c39f932c2c0736a67ab7ca6c32326649db7f56b0737e51f010d78bd944ea",
    "cn2-size_1001_n2":
        "7e847f85cd901cdc01ac6582a57ca2f2bb8974fa981a142d2225444366d8515f",
    "cn3a-sizedecl_1000_n2":
        "e7fbf8a6eb9ee573c7743d0e6d25ce53ccdff8a9924c1375e0111ee7c19cad45",
    "cn3b-sizeomit_1000_n2":
        "e9f91e129e8dddf11b545e0534dea8129ec9ebf9d503cdf23b62e2a7878fe471",
    "cn4-cost_1000_n2":
        "b52c921a2a19844b00fa63da40f54cc9ea7548bbd62aec1806dd6053b4d6906b",
    "cn4-cost_1001_n2":
        "a1356080f26aae78346fdea243e8a13ce5e6d1787899634dd704ef11f3e8d07c",
    "cn5a-blockfirst_1000_n2":
        "3f7087dcbaa8f4a6f939b072e705d4afc765e2f157fb9f709ff700741f01fe5b",
    "cn5b-blocklast_1000_n2":
        "c7e2eb1d66ab2feade2ccc786eb6fdc53136979b30e6681c8b71bcfacd3c106f",
    "cn6a-cascade_1000_n2":
        "3537728109eb987d81a6c2e0b6986a43c8d03bffbf2f8cc7611fb7d7a3d14f25",
    "cn6a-cascade_1001_n2":
        "4e077232880a8f3ce0839edfd2eb5d881be54897690055779eaba93e273915b5",
    "cn6b-accumulate_1000_n2":
        "45a6b3f91d6e0bb34896d51973f91b41ffadfefcce4d2a89f2942349f56ca546",
    "cn7a-teams_1000_n4":
        "6a9edf837be007f7d7b8114773eddb72bb9529c7bee2af50650c5c04f5c990da",
    "cn7a-teams_1000_n4t1122":
        "ef4652ae439b765f7c064836e6c8f0910bf3ec0b1485b472e34eba7998cd102f",
    "cn7b-samezones_1000_n2":
        "4d309336fe1bc50235cd96d178b5f37b3e3224a624a095d09c2f29b0aabe1448",
    "cn7b-samezones_1001_n2":
        "805ce4d38cb67a3be3fbbc6c01e0f86bf5e43aba8ba18e5b56ae0536f5f49547",
    "cn7c-zones_1000_n2":
        "6b5ed1b420469e74c0f4b29ad38c108eb2a4deacf12f2c385bc9f7aacbdc545d",
    "cn7d-nonplayer_1000_n2":
        "96b2267ef9046dbe71468883fd1afff5e450dedea54a66a727c18145243fb5a2",
    "cn7d-nonplayer_1001_n2":
        "ead0942e5473f14296752999b61fd24f27c96a7d951af521de04619c7d20b8c0",
    "cn7e-teamsnonplayer_1000_n4t1122":
        "dcc88740e93000b699ceddac2a0a18ef8a253a7bb568ab41bf32d6dd31c8ebca",
    "cn8a-dig_1000_n2":
        "e5709d2f26c3fcd8e8fbaf832a44803c202a33c9acf0722692975408d3f54dfd",
    "cn8a-dig_1001_n2":
        "2bab86c293ae56a849ba8f731eed28bb48807a3097a0bcb1ede73710e3a4923a",
    "cn8b-ford_1000_n2":
        "2275f2e3c8aba4863bdf3cff15267141f86824555c8f9bef7f999570805aec4d",
    "cn8c-beachterrain_1000_n2":
        "fe7acaa371fcb3d07cde3672cd9532afccdabb11ffd033bcbde2f074f96d1a47",
    "cn9-burn_1000_n2":
        "66c7b86dd45d4ac0e4437963a060e3158c50e9c1a0c64dc36f7c1a50ee985ead",
    "k1-overlap_1002_n2":
        "1e7d5fa4587cca068fb3057e2035f104c88b6099f1bbe45e39bc5040842e6585",
    "k1-overlap_1003_n2":
        "d452b44a6f92a8a802d3b59008696a9a445a766a2feea80f29eae9844b3cb3b5",
    "k10a-samezones_1002_n2":
        "1340e4bebb23eff3dc04ec1a83ef5f173ccae5f4fbc578b989cf79138acf1e81",
    "k10a-samezones_1003_n2":
        "7d13b7b38a2f2befa88e7be790f42e67f82c1ac437c87b9ec45cb8b1075d62c2",
    "k10b-alllands_1002_n2":
        "3f8fefbccaef12a62e55b68a7d22f5880dfd1b827619a1367d500474d5343c61",
    "k10b-alllands_1003_n2":
        "d6382d364290b0fe8ea308e586e2e80a91cf771cf336640ba6416bda30ca5cf6",
    "k2-nonplayer_1002_n3":
        "3169bb5c99f6984c6de5ca52b2189762f75953fca43d8aee359d44642bf202ca",
    "k2-nonplayer_1003_n3":
        "9dfe166bbf4e2056e2b24ffe0d1468428255422e985f15a836fd9c140d621c06",
    "k3-coast_1002_n2":
        "ed4aeaa686c79596bfc0b57c3f1557c151feb86bf646f830e89ea3db5b12c092",
    "k3-coast_1003_n2":
        "1ab43365a89bfb583bd8948968f502fcf2841f6750c1784ada966b0d48098208",
    "ge3-many_1000_n2_size-240":
        "9595b61a1ab85d76f1ec9656ebd72e4917b0bb3a4f151b05483b011596bbbb75",
    "ob11-scaling_1000_n2":
        "18d3fa3e40adb766469035f96a4209fcfbabcac2f9528f123554aa669f5e83b7",
    "ob11-scaling_1000_n2_size-200":
        "7946eadaa397d4655bc94dce171d49d73b3b448d01bdbe398b42028655bbd459",
    "ob11-scaling_1000_n4":
        "c56673e75357e43cc7cd261fb2c81720a7bcc693c98b7c872588ff9907d4e5fb",
    "u1-actor_1002_n2-brit":
        "a5802e43dc6d0a1b552518ad67b2ab21e6b4cbd746a93d24289be07ee3f7efad",
    "u1-actor_1003_n2-brit":
        "c661309b64ad1a7fcf4c0c5c457374615a4f556e30a55dd82ffcda95867e49f5",
    "u1-actor_1004_n2-brit":
        "9bc45dea3ced7044b44a3653ca2dafdd75d11ff8507d72d1ff6b08615a71d119",
    "u1-actor_1005_n2-brit":
        "5fa5d6ce8bf91d8867a12499b9ace0948b59943b965f3d301d2c39669ca63863",
    "k7-owned_1002_n2":
        "f851e37a77124bfe91b468b7a862c9fd67d64378277daa51cd6016e1c2fc118f",
    "k7-owned_1003_n2":
        "00323150e76f338ad31eaeb5df496881056c548549e7ee80b89235714d9fa996",
    "ob9-starts_1000_n2-brit":
        "dcef26b45826b3957d53afd3413bfd95291a1012fbc353f074e453ba76b2edc0",
    "ob9-starts_1001_n2-brit":
        "cf2301c374ff6b5cb308d84344a648a56de01ba775bb7ef97c13b58bc2efd13a",
    "k7-owned_1002_n2-brit":
        "c5264e7394a1ee22f974d5646335aa977262616233cfe185294f885ed11fcf2a",
    "k8-civs_1002_n4-brit-azt-inca-gurj":
        "01f89e76aefbd60acbecd6e653f2dfaf0a6df91d5887aced629601e3cd36a0cd",
    "ob7-actor_1000_n2":
        "77d1b6a005c01fb55c4cc5a177687067f38502714bbad0afdfdef7e784f5b649",
    "ob7-actor_1001_n2":
        "36c49130eac7fb8d46b3633e7cec248c78cebbb720a40f77555975b49ba4e435",
    "ob7-actor_1004_n2":
        "e60eea6f49a4aaaf69f50dc436db92210e806c3e609216779524b06be6cb67aa",
    "ob9-starts_1000_n2-brit-azt":
        "4a92ef399c54a65877bb6f4f036e8ad1d1b969df14cb6d3bd186b36a2fcb5bd3",
}
SCRIPTS = {
    "cl1-default":
        "c0741228e492e06cca5e168f29acaeffa91edbea8794b52a739bce41d9f6afff",
    "el5-players":
        "26ca55c6ab71d61dc8c34aad5279e3599cdc593f735a2621eac9c9fbe6d595f2",
    "go3-small":
        "36f3f04856c3b5a7a119b9c0879ad5342bd77565e76a033512af0760808c1d8d",
    "c1-conf":
        "8c37af7ebc418efb284c01c9874f15332c7bf38f432292359da95479c71e41b6",
    "c2-conf-circ":
        "c8c930c0ee89cb05fadcac9261d33405a16d27e89d1c306615a6f574ecd6cf79",
    "c3-conf100":
        "92da606cd7ebb12640a9f0f6dd165edfa220e7b4ecd85adb8e4413e37374b130",
    "c4-desert":
        "4ce6946ab8431725b82c5b0407dae096fd52c57798c1fdb02a4b61645cf79da5",
    "c4-water":
        "b8adfb59044e884e993e63353bca67fe5cc06b8be68db02469944b9155593c90",
    "e4-hillwater":
        "5f843d0de63dc37eb5b94c08351029e317a048f45ebcdc810d2db933e2306fc5",
    "e5-coast":
        "e3f6553f3d05fd3253d5ff5136630610f481cc0c1b934a8be97191fa88c6dc92",
    "gt1-beachfirst":
        "8ebe71da9373b0b1d9476c8efdaff99c2e3e1277ede9a4105d61eea8ac255525",
    "gt2-flatwater":
        "6ad83bd033b1c94c7db112bee0e4bed055a26d538aeeae584efbabdb432e0090",
    "gt5-beachmark":
        "2bbe4ed661e76cb35537c1a16cef2d10f8fb520fad1be213d1effcc364e78b08",
    "lh1-heights":
        "38e64157dc03b232a78cef39b9941e475e8e281b2de40d7efa5b762adb809c1e",
    "p2-border":
        "368f9b6dabaaa8ae31872512b73b8036fd9a5f85bb46221ec95a6901e0933bd1",
    "t7-water":
        "1d760fe573e28591cbd371bb43271bdc09cb82301055063e08899a6087f3e816",
    "wc1-water":
        "a90502f2e0421251cac3618000177fa08eb4a8a0fb11858b75155a79f80dbd69",
    "p4-players": "b0c089661c6075d1a7cf338c3649a58aefbeeb66bade34cd7b48571802a9a39c",
    "c9-foundation":
        "8ef8fbffb7553d23af994efa05fef4c7a9f7aa8b40176442b7700d1ceb15be27",
    "k7-owned":
        "f640502f04f7e98815dc21246dd73cb5c39e705ecd2f28317ef6dbfc538f3d38",
    "k8-civs":
        "a08d97e4a035974435c2e05438d9b709aa9238fec13985d3e646621b07bbd1a7",
    "ob9-starts":
        "18794a90f28630afb64e2f83226e52eeb26513cc715d2ac00b66d786704a7f7a",
    "ck-b1-villroute":
        "12871c38e3096c0b8ce5937f716b78418d2c741153c4fbaf8bbdb9627ca2c961",
    "cm-q3-fractions":
        "a8c6658fd57d55a0f8973178786721b464b45411c1f2c2bf0376a9cf9d02a90e",
    "cm-w5-actorarea":
        "f2ee7c5b64424ee071a6b7b943e2a3e09121281acf7f01eeaf0f3f57e0c068b9",
    "cn1-path":
        "5aa64efbbccd38d77618dc000a5ddf69c7dc2741e04e54ee632232ae20940444",
    "cn2-size":
        "4abceaef2b91680f886227021901977d60c5365b34687209e79e62e15ab24141",
    "cn3a-sizedecl":
        "48ab57d97e55a44118715444e8d0e8ec54c0832be5ee03a92ff0fd647cc8afeb",
    "cn3b-sizeomit":
        "b17e635d8b2b1ddc69dd852f586ed94bd3c955d4266d65f3870f5da272732a68",
    "cn4-cost":
        "014716d9f293db35fb88a20dd2428b954abc5295ff18a4a747eff5989de6ab57",
    "cn5a-blockfirst":
        "43ef351128dc6db39d00776b9c3612df1a1b65a7abd832b0fcd8823e40d7aa23",
    "cn5b-blocklast":
        "37c2db31b0465d8848892ddead08917fe49d0702ac7690ec61d7f56b8d18cc98",
    "cn6a-cascade":
        "f0c29b696b072d75538f6c6bba01f65a59cb19657afb28d6268608fa1cfe5b72",
    "cn6b-accumulate":
        "24ce13cdd53caee3867ce57ca13500d679fac57a4c89fde140207661a2591b0f",
    "cn7a-teams":
        "f5bf6179c4fe613b5132a8bcf6e0adc3906cd0ea9a6ea7018bcf9b0afc66b3ad",
    "cn7b-samezones":
        "670fa17d8d2c79c1b4e5af35e0b278adefc624e2a33b5ec748d7870abfb9f7f9",
    "cn7c-zones":
        "56603c13544c09bdf63b8d6f721feb5d0e6f34b2de6c2d3591747a7cfab3fd52",
    "cn7d-nonplayer":
        "279183b9781afb6e243fb169fa745040373fc2d497303d48ac6e905bea6268c9",
    "cn7e-teamsnonplayer":
        "bfa09fc4ab5c7a2d770d188d5b3cd2ef1b49d57e9210c03958b90090f283f23e",
    "cn8a-dig":
        "7229142d5939bd582888f2dcd3a22420002d269b7563522edebf5c2ba3448675",
    "cn8b-ford":
        "414651691f24c9509c6cbef2ed4ed84821936194606a435b44151ddbe7ae3093",
    "cn8c-beachterrain":
        "11a04587af15a9f4861b19c27506bfbea07d0247f7b9416a5f2933e3c5306a65",
    "cn9-burn":
        "6a4dc6841530bbbe605c446d60c6a6f88faeb7c63b3a66c9eeca1055324bb9b3",
    "k1-overlap":
        "7c1e8a15790121ca0948d2456b31d35ce492be84c6ad779dc80d9566c945306a",
    "k10a-samezones":
        "7243987e9914e61af67bb60c81dc237ac2cb4e269c5492488d133cc2fa24af74",
    "k10b-alllands":
        "9e372cb97048262743f14afa96563c1a6025c644d7039d885f9d5ff0175c660b",
    "k2-nonplayer":
        "9c5dcea5629e6dcc500c7829cd41a10c6f8756324d03bc945312e99ca376555e",
    "k3-coast":
        "48d0032b226ca77da966503f4be28270e06c29c42a994b2672546ec93868e8e1",
    "ge3-many":
        "eabe1ce030cd001c45a734c33c80bfa5563fda6c4bf7a29452b5e5bffea695fb",
    "ob11-scaling":
        "45dba37cd6e53acb2615d63c570a0a803791c894c7f7281017f9c630145a49f1",
    "u1-actor":
        "6351e52a1e43a9648523a4f35dd47358c0f254c67041f85be62f35dde541b12c",
}


@unittest.skipUnless(os.environ.get("AOE2_MAP_DE_STUDY") and os.environ.get("AOE2_TEST_PROFILES"),
                     "needs local public editor probes and a live-v1 conversion")
class EditorExports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(os.environ["AOE2_MAP_DE_STUDY"])
        cls.profile = converted.load("match", Path(os.environ["AOE2_TEST_PROFILES"]))

    def scene(self, name):
        data = (self.root / "scenarios" / f"RMSTEST_{name}.aoe2scenario").read_bytes()
        self.assertEqual(sha256(data).hexdigest(), HASHES[name])
        raw = read_binary(data, ".aoe2scenario")
        self.assertEqual(raw["source"]["version"], "1.59")
        return raw

    def test_editor_comparison_exposes_one_way_and_unused_allies(self):
        from sim.maps.visual import ComparisonPage

        script = self.root / "probes" / "p4-players.rms"
        code = script.read_bytes()
        self.assertEqual(sha256(code).hexdigest(), SCRIPTS["p4-players"])
        scenes = []
        for suffix in ("n5t11022", "n4r"):
            name = "p4-players_1000_"+suffix
            file = self.root / "scenarios" / f"RMSTEST_{name}.aoe2scenario"
            data = file.read_bytes()
            self.assertEqual(sha256(data).hexdigest(), HASHES[name])
            scenes.append((file.name, data, 1000))
        with TemporaryDirectory() as base:
            target = Path(base) / "local.html"
            page = ComparisonPage(target)
            result = compare_scenarios(self.profile, script.name, code, {}, scenes, capture=page.capture)
            page.write(result)
            payload = target.read_text(encoding="utf8").split('id="source" type="application/json">')[1]
            _, (first, second) = json.loads(payload.split("</script>")[0])
        self.assertEqual(result["failedInputs"], 1)
        five, four = result["runs"]
        self.assertEqual(five["editorDiplomacy"], dict(activeSeats=[1, 2, 3, 4, 5], oneWayAllies=[[3, 4]],
                                                       alliesOutsideActive=[[5, 6]]))
        self.assertEqual(four["editorDiplomacy"], dict(activeSeats=[1, 2, 3, 4], oneWayAllies=[],
                                                       alliesOutsideActive=[[4, 5]]))
        self.assertIsNone(five["settings"]["teams"])
        self.assertIsNone(five["generated"])
        self.assertIsNone(five["repeatIdentical"])
        self.assertIn("外交", five["error"])
        self.assertTrue(four["repeatIdentical"])
        self.assertTrue(four["generated"]["blocked"])
        self.assertEqual(four["settings"]["teams"], [None]*4)
        for (meta, ref, _), row in zip((first, second), (five, four), strict=True):
            self.assertEqual(meta["editorDiplomacy"], row["editorDiplomacy"])
            self.assertEqual(ref["id"], row["reference"]["id"])
            self.assertTrue(ref["blocked"])
        self.assertIsNone(first[2])
        self.assertEqual(second[2]["id"], four["generated"]["id"])

    def test_lobby_position_setting_changes_generated_land_but_never_read_back_from_scene(self):
        script = self.root / "probes" / "p4-players.rms"
        code = script.read_bytes()
        self.assertEqual(sha256(code).hexdigest(), SCRIPTS[script.stem])
        cases = []
        for suffix in ("n4", "n4r"):
            name = "p4-players_1000_" + suffix
            scene = self.root / "scenarios" / f"RMSTEST_{name}.aoe2scenario"
            data = scene.read_bytes()
            self.assertEqual(sha256(data).hexdigest(), HASHES[name])
            cases.append((scene.name, data, 1000))
        generated = []
        for fixed, expected in ((True, [0, 798]), (False, [798, 0])):
            result = compare_scenarios(self.profile, script.name, code, {}, cases, team_positions=fixed)
            self.assertEqual(result["failedInputs"], 0)
            self.assertEqual([row["generated"]["comparison"]["terrainIdChanged"]
                              for row in result["runs"]], expected)
            a, b = result["runs"]
            self.assertEqual(a["generated"]["id"], b["generated"]["id"])
            generated.append(a["generated"]["id"])
            for row in result["runs"]:
                self.assertTrue(row["repeatIdentical"])
                self.assertIs(row["settings"]["team_positions"], fixed)
                self.assertIs(row["generated"]["source"]["teamPositions"], fixed)
                self.assertEqual(row["settings"]["teams"], [None]*4)
                self.assertFalse(result["trainingEligible"])
        self.assertNotEqual(*generated)

    def test_neutral_houses_and_barracks_keep_footprints_outside_player_slots(self):
        from sim.map import Grid
        from sim.maps.library import features, preview
        for seed in (1004, 1005):
            ref, got = self.pair(f"c9-foundation_{seed}_n2-brit")
            self.assertIn("capture_1", self.blocked(ref))
            for doc, flag in ((ref, 1), (got, None)):
                self.assertTrue({"object_70", "object_12"} <= self.blocked(doc))
                self.assertFalse(doc["trainingEligible"])
                self.assertIsNone(measure(doc, profile=self.profile).get("workerAccess"))
                self.assertNotIn("neutralBuildings", features(doc))
                view = preview(doc)
                lots = view["neutralBuildings"]
                self.assertEqual(Counter(o["id"] for o in lots), {70: 3, 12: 2})
                self.assertEqual(Counter(o["id"] for o in doc["original"]["objects"] if o["owner"]),
                                 {109: 2, 70: 6, 12: 2, 68: 2})
                self.assertEqual(Counter(u[0] for u in view["units"]), {1: 6, 2: 6})
                raw = {o["ref"]: o for o in doc["original"]["objects"]}
                occupied = set()
                for o in lots:
                    orig = raw[o["ref"]]
                    self.assertEqual((o["id"], o["pos"], o["capture"]), (orig["id"], orig["pos"], flag))
                    self.assertEqual(orig["owner"], 0)
                    self.assertEqual(o["size"], {70: [2, 2], 12: [3, 3]}[o["id"]])
                    cells = set(Grid.footprint(o["pos"], tuple(o["size"])))
                    self.assertFalse(occupied & cells)
                    occupied.update(cells)
                self.assertEqual(len(occupied), 30)
                for reverse in (False, True):
                    with self.assertRaises(ValueError):
                        create(doc, self.profile, seed=771, duration=30, reverse=reverse)
            result = measure(got, ref, profile=self.profile)["comparison"]["neutralBuildings"]
            self.assertEqual(result["generated"], {"70": 3, "12": 2})
            self.assertEqual(result["generated"], result["reference"])
            self.assertGreater(result["missing"], 0)
            self.assertEqual(result["extra"], result["missing"])

    def test_editor_gate_spans_match_both_walls_without_faking_permission(self):
        from sim.map import Grid
        from sim.maps.library import features, preview
        for seed in (1013, 1014):
            ref, got = self.pair(f"cm-w5-actorarea_{seed}_n2-brit")
            self.assertEqual(got["source"]["wallEnclosurePreview"], 1)
            self.assertIn("rms_wall_line", self.blocked(got))
            for doc, capture in ((ref, 0), (got, None)):
                self.assertTrue({"object_64", "object_88"} <= self.blocked(doc))
                self.assertNotIn("gates", features(doc))
                self.assertFalse(doc["trainingEligible"])
                self.assertIsNone(measure(doc, profile=self.profile).get("workerAccess"))
                view = preview(doc)
                gates = view["gates"]
                walls = {tuple(pos): owner for owner, name, pos in view["units"] if name == "wall"}
                self.assertEqual(len(walls), 120)
                self.assertEqual(len(view["units"]), 122)
                self.assertEqual(Counter((g["owner"], g["id"]) for g in gates),
                                 {(seat, oid): 2 for seat in (1, 2) for oid in (64, 88)})
                raw = {o["ref"]: o for o in doc["original"]["objects"]}
                cells = set()
                for g in gates:
                    o = raw[g["ref"]]
                    self.assertEqual((g["id"], g["owner"], g["pos"], g["capture"]),
                                     (o["id"], o["owner"], o["pos"], capture))
                    self.assertEqual(g["size"], {64: [4, 1], 88: [1, 4]}[g["id"]])
                    x, y = g["pos"]
                    dx, dy = (1, 0) if g["id"] == 64 else (0, 1)
                    for dist in (-2.5, 2.5):
                        self.assertEqual(walls[x + dx*dist, y + dy*dist], g["owner"])
                    for i, j in Grid.footprint(g["pos"], tuple(g["size"])):
                        self.assertNotIn((i + .5, j + .5), walls)
                        cells.add((i, j))
                self.assertEqual(len(cells), 32)
                for reverse in (False, True):
                    for candidate in (doc, dict(doc, issues=[])):
                        with self.assertRaisesRegex(ValueError, "只能预览"):
                            create(candidate, self.profile, seed=771, duration=30, reverse=reverse)
                wall_cells = {(floor(x), floor(y)) for x, y in walls} | cells
                self.assertEqual(len(wall_cells), 152)
                self.assertFalse(wall_cells.intersection(tuple(map(floor, n["pos"])) for n in doc["scenario"]["nodes"]))
                # The first gold directive asks for 12 individual objects
                # per player outside a one-tile border around the walls.
                gold = [tuple(map(floor, o["pos"])) for o in doc["original"]["objects"] if o["id"] == 66]
                self.assertEqual(len(gold), 36)
                for start in doc["starts"].values():
                    near = [(x, y) for x, y in gold if max(abs(x-start[0]), abs(y-start[1])) <= 14]
                    self.assertGreaterEqual(len(near), 12)
                    for x, y in near:
                        self.assertTrue(all(max(abs(x-i), abs(y-j)) >= 2 for i, j in wall_cells))
            summary = measure(got, ref, profile=self.profile)["comparison"]
            self.assertEqual(summary["gates"], dict(generated={"64": 4, "88": 4},
                                                     reference={"64": 4, "88": 4}, extra=0, missing=0))
            self.assertEqual(summary["wallOffsetsFromBases"], dict(matched=128, extra=0, missing=0))
            self.assertTrue(summary["startsEqual"])
            self.assertEqual(summary["terrainIdChanged"], 0)
            self.assertEqual(summary["units"]["extra"], 0)
            self.assertEqual(summary["units"]["missing"], 0)
            # A matching perimeter does not establish equal opening objects.
            for part in ("extra", "missing"):
                self.assertEqual(summary["resources"][part], {1013: 74, 1014: 72}[seed])

    def test_starting_land_sizes_against_unmodified_editor_exports(self):
        # Keep the old count baseline and also compare the full masks and seats.
        cases = (("k7-owned_1002_n2-brit", 2, 1002, 2150, 1800),
                 ("k8-civs_1002_n4-brit-azt-inca-gurj", 4, 1002, 913, 484),
                 ("u1-actor_1002_n2-brit", 2, 1002, 540, 300),
                 ("ob9-starts_1000_n2-brit-azt", 2, 1000, 6705, 5760),
                 ("ck-b1-villroute_1009_n2-brit", 2, 1009, 722, 352),
                 ("ck-b1-villroute_1010_n2-brit", 2, 1010, 722, 314))
        for name, players, seed, actual, previous in cases:
            probe = name.split("_")[0]
            ref = project(self.scene(name), self.profile)
            path = self.root / "probes" / (probe + ".rms")
            data = path.read_bytes()
            self.assertEqual(sha256(data).hexdigest(), SCRIPTS[probe])
            def run():
                return generate(path.name, data, self.profile, seed=seed, players=players, size=120)
            projected = run()
            self.assertEqual(key(projected), key(run()))
            self.assertFalse([i for i in projected["issues"] if i["level"] == "block"])
            self.assertEqual(projected["source"]["behaviorVersion"], 0)
            self.assertEqual(projected["source"]["deSeedParity"], "not_verified")
            self.assertFalse(projected["trainingEligible"])
            self.assertEqual(sum(row.count(6) for row in ref["terrainIds"]), actual)
            count = sum(row.count(6) for row in projected["terrainIds"])
            self.assertLess(abs(count-actual), abs(previous-actual), name)
            self.assertEqual(projected["terrainIds"], ref["terrainIds"], name)
            self.assertEqual(projected["starts"], ref["starts"], name)
            audit(create(projected, self.profile, seed=771, duration=120))

    def test_conditional_land_measurement_does_not_replace_the_actual_seed_result(self):
        name = "k8-civs_1002_n4-brit-azt-inca-gurj"
        path = self.root / "probes" / "k8-civs.rms"
        scene = self.root / "scenarios" / f"RMSTEST_{name}.aoe2scenario"
        code, raw = path.read_bytes(), scene.read_bytes()
        self.assertEqual(sha256(code).hexdigest(), SCRIPTS["k8-civs"])
        self.assertEqual(sha256(raw).hexdigest(), HASHES[name])
        result = compare_scenarios(self.profile, path.name, code, {}, [(name, raw, 1002)])
        row, = result["runs"]
        self.assertTrue(row["repeatIdentical"])
        self.assertEqual(row["scriptMatch"], "not_verified")
        self.assertEqual(row["deSeedParity"], "not_verified")
        report = row["generated"]["comparison"]
        self.assertTrue(report["startsEqual"])
        self.assertEqual(report["nearestStartBySeat"]["generated"], report["nearestStartBySeat"]["reference"])
        self.assertEqual(report["nearestStartBySeat"]["reference"],
                         {"1": 79.906, "2": 73.348, "3": 73.498, "4": 73.348})
        self.assertEqual(report["terrainCountMismatch"], 0)
        self.assertEqual(report["terrainIdChanged"], 0)
        self.assertEqual(report["units"]["missing"], 0)
        self.assertEqual(report["resources"]["missing"], 0)
        probe = report["landAtReferenceStarts"]
        self.assertTrue(probe["measured"])
        self.assertEqual(probe["condition"], "observed_town_centres")
        self.assertFalse(probe["trainingEligible"])
        self.assertEqual(probe["terrainIdChanged"], 0)
        self.assertEqual(probe["terrainCountMismatch"], 0)
        self.assertNotIn("terrainIds", probe)
        self.assertNotIn("scenario", probe)
        self.assertFalse(result["trainingEligible"] or result["calibrated"])

        # Negative control. The same reference cannot fix the wrong seed or
        # replace the primary measurement with one anchored at measured TCs.
        other, = compare_scenarios(self.profile, path.name, code, {}, [(name, raw, 1003)])["runs"]
        self.assertEqual(other["reference"]["id"], row["reference"]["id"])
        self.assertNotEqual(other["generated"]["id"], row["generated"]["id"])
        drift = other["generated"]["comparison"]
        self.assertFalse(drift["startsEqual"])
        self.assertEqual(drift["terrainIdChanged"], 932)
        self.assertEqual(drift["landAtReferenceStarts"]["terrainIdChanged"], 209)
        self.assertEqual(other["deSeedParity"], "not_verified")

    def test_owned_opening_has_sheep_without_extra_neutral_resources_or_relics(self):
        raw = self.scene("k7-owned_1002_n2-brit")
        ref = project(raw, self.profile)
        script = self.root / "probes" / "k7-owned.rms"
        code = script.read_bytes()
        self.assertEqual(sha256(code).hexdigest(), "f640502f04f7e98815dc21246dd73cb5c39e705ecd2f28317ef6dbfc538f3d38")
        def run():
            return generate(script.name, code, self.profile, seed=1002, players=2, size=120)
        sample = run()
        self.assertEqual(key(run()), key(sample))
        for doc in (ref, sample):
            self.assertFalse(doc["trainingEligible"])
            self.assertFalse([i for i in doc["issues"] if i["level"] == "block"])
            self.assertEqual(Counter(doc["markers"]["herdOwners"].values()), {1: 2, 2: 2})
            self.assertFalse(doc["markers"]["relics"])
            w = create(doc, self.profile, seed=771, duration=90)
            audit(w)
            self.assertEqual(len(w.nodes), 4)
            self.assertEqual(Counter(a.keeper for a in w.livestock.animals.values()), {1: 2, 2: 2})
        self.assertEqual(len([i for i in sample["issues"] if i["code"].startswith("player_resource_")]), 7)
        self.assertEqual(sample["starts"], ref["starts"])
        self.assertEqual(sample["source"]["deSeedParity"], "not_verified")

    def test_scout_exists_only_at_the_recorded_opening_and_is_not_unlocked(self):
        for source, owners in (("k8-civs_1002_n4-brit-azt-inca-gurj", [2, 3]),
                               ("ob9-starts_1000_n2-brit-azt", [2])):
            raw = self.scene(source)
            original = deepcopy(raw)
            doc = project(raw, self.profile)
            self.assertFalse([i for i in doc["issues"] if i["level"] == "block"])
            self.assertEqual(sorted(doc["markers"]["placedScouts"].values()), owners)
            for reverse in (False, True):
                w = create(doc, self.profile, seed=771, duration=90, reverse=reverse)
                audit(w)
                for seat in owners:
                    actor, = [u for u in w.units.values() if u.owner == seat and u.kind == "scout"]
                    record, = [o for o in raw["objects"] if o["owner"] == seat and o["id"] == 448]
                    x, y = record["pos"]
                    self.assertEqual(actor.pos, (raw["width"]-x if reverse else x, y))
                    self.assertIn("scout", w.players[seat].disabled)
                    before = w.checksum()
                    with self.assertRaisesRegex(ValueError, "disabled unit"):
                        w.spawn(seat, "scout", actor.pos)
                    self.assertEqual(w.checksum(), before)
                    # Isolate the technology check from age, cost and producer availability.
                    p = deepcopy(w.players[seat])
                    p.age, p.stock = 4, [5000]*4
                    kind = p.types["scout"]
                    self.assertFalse(unlocked(w, p, kind))
                    producer = SimpleNamespace(id=99, kind="stable", queue=[], builders_needed=0)
                    self.assertEqual(_queue(w, p, producer, Order(99, "train", item="scout")), "locked")
                    self.assertFalse(producer.queue)
                    self.assertEqual(p.stock, [5000]*4)
                    p.disabled = p.disabled-{"scout"}
                    self.assertTrue(unlocked(w, p, kind))
                w.step({})
                audit(w)
            self.assertEqual(raw, original)
            # A stale or fabricated annotation must not authorize unrelated objects.
            other = deepcopy(doc)
            other["markers"]["placedScouts"]["arbitrary"] = 2
            with self.assertRaisesRegex(ValueError, "预放侦察兵"):
                create(other, self.profile, seed=771, duration=90)

    def test_original_game_animals_follow_seen_handles_without_a_second_food_source(self):
        from sim.maps import fog
        for name in ("u1-actor_1002_n2-brit", "k8-civs_1002_n4-brit-azt-inca-gurj"):
            raw = self.scene(name)
            doc = project(raw, self.profile)
            species = {48: "boar", 65: "deer"}
            animals = [o for o in raw["objects"] if o["id"] in species]
            expected = Counter(species[o["id"]] for o in animals)
            self.assertGreater(expected["deer"], 0)
            if name.startswith("u1"):
                self.assertGreater(expected["boar"], 0)
            for reverse in (False, True):
                w = create(doc, self.profile, seed=771, duration=120, reverse=reverse)
                audit(w)
                self.assertEqual(len(w.nodes), len(doc["scenario"]["nodes"]))
                self.assertEqual(Counter(w.fixed_prey.values()), expected)
                self.assertEqual(Counter((w.nodes[uid].pos, s) for uid, s in w.fixed_prey.items()),
                                 Counter(((raw["width"]-o["pos"][0] if reverse else o["pos"][0],
                                           o["pos"][1]), species[o["id"]]) for o in animals))
                bots = {i: SimpleNamespace(grid=fog.empty(w), home=(0, 0)) for i in w.players}
                fog.refresh(w, bots)
                for i, bot in bots.items():
                    visible = {-j: w.fixed_prey[uid] for j, uid in enumerate(w.players[i].resources, 1)
                               if uid in w.fixed_prey}
                    self.assertEqual(bot.grid.observed_prey, visible)
                    self.assertLess(len(visible), len(animals))
                    self.assertEqual({h for h, source in w.observe(i).harvest_sources if source == "hunt"},
                                     set(visible))
                self.assertFalse(doc["trainingEligible"])

    def test_retired_wood_does_not_add_food_wood_or_obstacles(self):
        raw = self.scene("ck-b1-villroute_1009_n2-brit")
        doc = project(raw, self.profile)
        forest = [n for n in doc["scenario"]["nodes"] if n["source"] == "forest"]
        active = {tuple(o["pos"]) for o in raw["objects"] if o["id"] == 411 and o["status"] == 2}
        self.assertEqual(len(forest), len(active))
        self.assertEqual({tuple(n["pos"]) for n in forest if n["blocks"]}, active)
        self.assertEqual(len(active), 9158)
        self.assertFalse([x for x in doc["issues"] if x["level"] == "block"])
        self.assertIn("large_forest", {x["code"] for x in doc["issues"]})
        for reverse in (False, True):
            w = create(doc, self.profile, seed=771, duration=120, reverse=reverse)
            audit(w)
            self.assertEqual(len(w.grid.forest), len(active))
            self.assertEqual(len(w.passage.remaining), len(active))
            self.assertEqual(len(w.units), 10)
            self.assertEqual(len(w.nodes), 9208)
            self.assertEqual({n.pos for n in w.nodes.values() if n.id in w.passage.remaining},
                             {(raw["width"]-x if reverse else x, y) for x, y in active})
            self.assertIsInstance(w.grid.forest, frozenset)
            self.assertFalse(hasattr(w.passage, "_opening_cells"))
        self.assertEqual(sum(n["amount"] for n in forest), 915800)
        self.assertEqual(next(i["count"] for i in doc["issues"] if i["code"] == "retired_tree_411"), 70)
        self.assertFalse(doc["trainingEligible"])

    def test_same_area_radius_admits_the_measured_gold_in_three_exports(self):
        script = self.root / "probes" / "ob7-actor.rms"
        code = script.read_bytes()
        for seed, expected in ((1000, 1), (1001, 0), (1004, 2)):
            raw = self.scene(f"ob7-actor_{seed}_n2")
            program = Reader(script.name, code, {}, seed, 2, raw["width"], Issues()).parse()
            zones = ActorAreas(raw["width"], lambda n: None)
            for x, y, number, radius, _ in program.actor_areas:
                zones.paint(number, radius, x, y)
            gold = next(b for b in program.blocks if b.name == "create_object" and b.number == 66)
            allowed = zones.selection(gold, None, 1)
            positions = [tuple(map(floor, o["pos"])) for o in raw["objects"] if o["id"] == 66]
            self.assertEqual(len(positions), 10)
            self.assertTrue(all(allowed(x, y, False) for x, y in positions))
            outside = sum(not any(max(abs(x-i), abs(y-j)) <= r for i, j, _, r, _ in program.actor_areas)
                          for x, y in positions)
            self.assertEqual(outside, expected)
            doc = project(raw, self.profile)
            generated = generate(script.name, code, self.profile, seed=seed, players=2, size=raw["width"])
            self.assertIn("geometry_only", self.blocked(generated))
            self.assertIsNone(_diff(generated, doc)["resourcesWithAmounts"])
            self.assertEqual(_diff(generated, doc)["projectedResourcesWithAmounts"], {"missing": 0, "extra": 0})
            self.assertIn("missing_start", {i["code"] for i in doc["issues"] if i["level"] == "block"})
            self.assertFalse(doc["starts"] or doc["trainingEligible"])

    def pair(self, name):
        probe, seed, *_ = name.split("_", 2)
        path = self.root / "probes" / f"{probe}.rms"
        code = path.read_bytes()
        self.assertEqual(sha256(code).hexdigest(), SCRIPTS[probe])
        ref = project(self.scene(name), self.profile)
        teams = [s["team"] for s in ref["scenario"]["slots"]]

        def replay():
            return generate(path.name, code, self.profile, seed=int(seed), players=len(teams),
                            size=len(ref["scenario"]["map"]["rows"]), teams=teams)

        got = replay()
        self.assertFalse(ref["trainingEligible"] or got["trainingEligible"])
        self.assertTrue(got["source"]["parsed"] and got["source"]["generated"])
        self.assertEqual(got["source"]["deSeedParity"], "not_verified")
        self.assertEqual(key(got), key(replay()))
        return ref, got

    @staticmethod
    def counts(doc):
        return Counter(o["id"] for o in doc["original"]["objects"] if o.get("status", 2) == 2)

    @staticmethod
    def blocked(doc):
        return {i["code"] for i in doc["issues"] if i["level"] == "block"}

    def test_inherited_land_has_no_gold_and_houses_fit_without_expanding(self):
        for seed in (1002, 1003, 1004, 1005):
            ref, got = self.pair(f"u1-actor_{seed}_n2-brit")
            self.assertTrue({"rms_empty_area", "rms_area_override"} <= {i["code"] for i in got["issues"]})
            for doc in (ref, got):
                self.assertFalse(self.blocked(doc))
                self.assertEqual(self.counts(doc)[66], 0)
                self.assertEqual(self.counts(doc)[70], 6)
                homes = doc["starts"]
                houses = [o for o in doc["original"]["objects"] if o["id"] == 70]
                for obj in houses:
                    origin = homes[str(obj["owner"])]
                    self.assertLessEqual(max(abs(a-b) for a, b in zip(origin, obj["pos"])), 14)
            self.assertEqual(got["starts"], ref["starts"])

    def test_illustration_stays_local_and_preserves_the_comparison(self):
        from sim.maps.visual import ComparisonPage

        script = self.root / "probes" / "ck-b1-villroute.rms"
        code = script.read_bytes()
        self.assertEqual(sha256(code).hexdigest(), SCRIPTS[script.stem])
        name = "ck-b1-villroute_1009_n2-brit"
        path = self.root / "scenarios" / f"RMSTEST_{name}.aoe2scenario"
        data = path.read_bytes()
        self.assertEqual(sha256(data).hexdigest(), HASHES[name])
        args = self.profile, script.name, code, {}, [(path.name, data, 1009)]
        plain = compare_scenarios(*args)
        with TemporaryDirectory() as base:
            target = Path(base) / "local.html"
            page = ComparisonPage(target)
            report = compare_scenarios(*args, capture=page.capture)
            page.write(report)
            payload = target.read_text(encoding="utf8").split('id="source" type="application/json">')[1]
            _, ((meta, left, right),) = json.loads(payload.split("</script>")[0])
        self.assertEqual(report, plain)
        self.assertFalse(plain["trainingEligible"])
        self.assertNotIn("clearingExamples", json.dumps(plain))
        run, = report["runs"]
        self.assertTrue(meta["repeatIdentical"])
        self.assertEqual(meta["diff"], json.loads(json.dumps(run["generated"]["comparison"])))
        for key_, side in (("reference", left), ("generated", right)):
            self.assertEqual(side["id"], run[key_]["id"])
            self.assertEqual(side["workerAccess"]["landLinks"], run[key_]["workerAccess"]["landLinks"])
        examples = left["map"]["clearingExamples"]
        self.assertEqual(set(examples), {"1-2", "2-1"})
        for cells in examples.values():
            self.assertEqual(len(set(map(tuple, cells))), 15)
            self.assertLessEqual(set(map(tuple, cells)), set(map(tuple, left["map"]["forest"])))
        self.assertEqual(right["map"]["clearingExamples"], examples)

    def test_all_starting_exits_workers_and_minimal_forest_openings(self):
        from sim.maps.access import opening_access
        from sim.maps.library import Library

        for seed in (1009, 1010):
            ref, got = self.pair(f"ck-b1-villroute_{seed}_n2-brit")
            for doc in (ref, got):
                state = create(doc, self.profile, seed=771, duration=5400)
                grid = state.grid
                frozen = grid.forest
                exits = {}
                report = opening_access(state, doc["starts"], doc["scenario"]["nodes"],
                                        self.profile.options["worker"], examples=exits)
                self.assertIs(grid.forest, frozen)
                observed = seed == 1009
                self.assertEqual(len(report["landLinks"]), 2)
                self.assertEqual(len(exits), 2 if observed else 0)
                for link in report["landLinks"]:
                    self.assertEqual((link["exits"], link["workers"]), (36, 3))
                    self.assertEqual((link["openExits"], link["openWorkers"]), (0, 0) if observed else (36, 3))
                    self.assertEqual([link["exitTrees"], link["workerTrees"]], [15, 15] if observed else [0, 0])
                    if not observed:
                        continue
                    a, b = str(link["origin"]), str(link["target"])
                    origin = grid.around(doc["starts"][a], 4, "land")
                    goal = doc["starts"][b]
                    trees = set(map(tuple, exits[a+"-"+b]))
                    self.assertEqual(len(trees), 15)
                    self.assertLessEqual(trees, frozen)
                    trace = deepcopy(grid)
                    trace.set_forest(frozen-trees)
                    self.assertTrue(trace.route(origin[0], goal, "land", 3))
                    # No marked cell is redundant in this witness.
                    for left in trees:
                        trace.set_forest(frozen-(trees-{left}))
                        self.assertFalse(trace.route(origin[0], goal, "land", 3))
                with TemporaryDirectory() as temp:
                    db = Library(self.profile, temp)
                    card = db.store("opening.aoe2scenario" if doc is ref else "opening.rms", doc)
                    self.assertNotIn("clearingExamples", card)
                    self.assertNotIn("landLinks", card)
                    receipt = db.worker_access(card["id"])
                    self.assertEqual(receipt["clearingExamples"], exits)
                    self.assertEqual(receipt["landLinks"], report["landLinks"])
                    self.assertFalse(receipt["trainingEligible"])
                    self.assertEqual(key(doc), card["id"])

    def test_generated_openings_match_editor_objects_but_preserve_independent_settings(self):
        prefixes = ("ck-b1-villroute_", "k7-owned_", "k8-civs_", "ob9-starts_", "u1-actor_")
        names = sorted(k for k in HASHES if k.startswith(prefixes))
        self.assertEqual(len(names), 13)
        for name in names:
            with self.subTest(name=name):
                ref, got = self.pair(name)
                self.assertFalse(self.blocked(ref) | self.blocked(got))
                placement = got["source"]["objectPlacement"]
                self.assertEqual(placement["method"], "land_stream")
                self.assertGreater(placement["endDraws"], placement["startDraws"])
                diff = _diff(got, ref)
                for field in ("heightChanged", "terrainIdChanged", "passabilityChanged"):
                    self.assertEqual(diff[field], 0)
                self.assertEqual(diff["forestChanged"], 0)
                self.assertIsNone(diff["resourcesWithAmounts"])
                for field in ("resources", "projectedResourcesWithAmounts", "units"):
                    self.assertEqual(diff[field], {"missing": 0, "extra": 0})
                for field in ("startsEqual", "animalPlacementsEqual", "relicsEqual", "teamRelationsEqual"):
                    self.assertTrue(diff[field], field)
                self.assertFalse(diff["slotsEqual"])
                self.assertTrue({"stock"} <= {e["field"] for e in diff["slotDifferences"]} <= {"stock", "civ"})
                self.assertFalse(got["trainingEligible"])
                self.assertEqual(got["source"]["deSeedParity"], "not_verified")
                audit(create(got, self.profile, seed=771, duration=120))

    def test_livestock_handles_are_separate_from_real_node_ids_and_unit_motion(self):
        from math import dist
        from sim.maps.diagnostics import _Movement, _herd_positions, _record_herds

        ref, normal = self.pair("u1-actor_1003_n2-brit")
        path = self.root / "probes" / "u1-actor.rms"
        ordered = generate(path.name, path.read_bytes(), self.profile, seed=1003,
                           players=2, size=120, editor_order=True)
        observed = []
        for doc in (normal, ordered, ref):
            world = create(doc, self.profile, seed=771, duration=120)
            self.assertFalse(doc["trainingEligible"])
            self.assertTrue(all(self.profile.options["worker"] != u.kind for u in world.units.values()))
            seat = 2
            visible = world.observe(seat).livestock
            handles = [h for h, k, live, _ in visible if live and k == seat]
            self.assertEqual(len(handles), 2)
            h = handles[0]
            uid = tuple(world.players[seat].resources)[-h-1]
            start = world.nodes[uid].pos
            self.assertNotEqual(h, uid)
            self.assertEqual(world.livestock.animals[uid].keeper, seat)
            grid = world.travel_grid(seat)
            goal = next(p for p in grid.around(start, 4, "land")
                        if dist(p, start) > 1 and grid.straight(start, p, "land"))
            before = _herd_positions(world)
            travel = _Movement()
            world.trace = True
            first = len(world.events)
            world.step({seat: (Order(h, "move", point=goal),)})
            for event in world.events[first:]:
                travel.command(event)
            _record_herds(world, before, travel)
            audit(world)
            actual = dist(start, world.nodes[uid].pos)
            self.assertGreater(actual, 0)
            self.assertEqual(travel.row(seat)["livestock"], dict(orders=1, moved=1, distance=round(actual, 3)))
            self.assertEqual(travel.row(seat)["units"], dict(orders=0, moved=0, distance=0))
            self.assertEqual(travel.row(1)["livestock"], dict(orders=0, moved=0, distance=0))
            observed.append(tuple(handles))
        self.assertNotEqual(observed[0], observed[1])
        self.assertEqual(observed[1], observed[2])

    def test_registration_option_does_not_substitute_the_reference_or_unlock_units(self):
        from sim.maps.opening_review import compare_openings

        for name in ("u1-actor_1003_n2-brit", "ck-b1-villroute_1009_n2-brit",
                     "ob9-starts_1000_n2-brit-azt", "k7-owned_1002_n2"):
            with self.subTest(name=name):
                ref, ordinary = self.pair(name)
                old_keys = key(ref), key(ordinary)
                source = ordinary["source"]
                path = self.root / "probes" / (name.split("_")[0] + ".rms")
                grouped = generate(path.name, path.read_bytes(), self.profile, seed=source["seed"],
                                   players=source["players"], teams=source["teams"], size=source["size"],
                                   editor_order=True)
                self.assertNotIn("registrationOrder", source)
                self.assertEqual(grouped["source"]["registrationOrder"], "editor.v1")
                self.assertFalse(self.blocked(grouped) or grouped["trainingEligible"])
                self.assertNotEqual(old_keys[1], key(grouped))
                grouped_key = key(grouped)
                self.assertEqual(grouped["scenario"]["slots"], ordinary["scenario"]["slots"])
                self.assertEqual(grouped["scenario"]["map"], ordinary["scenario"]["map"])
                self.assertEqual(grouped["original"], ordinary["original"])
                for field in ("starts", "terrainIds", "markers"):
                    self.assertEqual(grouped[field], ordinary[field], field)
                diff = _diff(grouped, ref)
                unmodified = _diff(ordinary, ref)
                self.assertEqual(diff["slotDifferences"], unmodified["slotDifferences"])
                self.assertFalse(diff["slotsEqual"])
                self.assertIsNone(diff["resourcesWithAmounts"])
                a = compare_openings(ordinary, ref, unmodified, self.profile)
                b = compare_openings(grouped, ref, diff, self.profile)
                self.assertEqual((key(ref), key(ordinary), key(grouped)), (*old_keys, grouped_key))
                self.assertFalse(b["trainingEligible"])
                if name.startswith("ob9-"):
                    for case in (a, b):
                        self.assertFalse(case["measured"])
                        self.assertEqual(case["reason"], "opening_rejected")
                        self.assertIn("scout", case["detail"])
                    continue
                self.assertTrue(b["measured"] and b["worldChecksumEqual"])
                self.assertEqual(b["unresolvedCivs"], [1, 2] if name.startswith("k7-") else [])
                for field in ("units", "nodes"):
                    self.assertEqual(b[field]["orderChanged"], 0)
                    self.assertEqual(b[field]["idChanged"], 0)
                self.assertTrue(b["prey"]["byIdEqual"] and b["herds"]["byIdEqual"])
                self.assertEqual(b["visibleResourcesChanged"] + b["visibleResourcesReordered"], [])
                if name.startswith("k7-"):
                    self.assertTrue(a["worldChecksumEqual"])
                else:
                    self.assertFalse(a["worldChecksumEqual"])
                    self.assertGreater(a["units"]["orderChanged"], 0)
                    self.assertEqual(a["units"]["idChanged"], 0)
                    self.assertGreater(a["nodes"]["idChanged"], 0)
                    self.assertTrue(a["prey"]["atPositionsEqual"] and not a["prey"]["byIdEqual"])
                    if name.startswith("u1-"):
                        self.assertTrue(a["visibleResourcesReordered"])
                        self.assertTrue(a["herds"]["atPositionsEqual"] and not a["herds"]["byIdEqual"])

    def test_forest_cells_and_remaining_objects_match(self):
        for seed, count in ((1009, 9158), (1010, 9136)):
            ref, got = self.pair(f"ck-b1-villroute_{seed}_n2-brit")
            self.assertFalse(self.blocked(ref) | self.blocked(got))
            self.assertEqual(got["source"]["terrainTrees"], count)
            for doc in (ref, got):
                self.assertEqual(sum(n["blocks"] for n in doc["scenario"]["nodes"]), count)
                self.assertIn("large_forest", {i["code"] for i in doc["issues"]})
            comparison = measure(got, ref, profile=self.profile)["comparison"]
            self.assertEqual(comparison["terrainIdChanged"], 0)
            self.assertEqual(comparison["passabilityChanged"], 0)
            self.assertTrue(comparison["startsEqual"])
            self.assertEqual({tuple(n["pos"]) for n in got["scenario"]["nodes"] if n["blocks"]},
                             {tuple(n["pos"]) for n in ref["scenario"]["nodes"] if n["blocks"]})
            for part in ("extra", "missing"):
                self.assertEqual(comparison["resources"][part], 0)
                self.assertEqual(comparison["units"][part], 0)

    def test_positive_half_counts_agree_but_turkey_capture_stays_blocked(self):
        for seed in (1013, 1014):
            ref, got = self.pair(f"cm-q3-fractions_{seed}_n2-brit")
            for doc in (ref, got):
                n = self.counts(doc)
                self.assertEqual([n[x] for x in (48, 65, 66, 594, 833)], [9, 25, 12, 3, 4])
            self.assertIn("capture_0", self.blocked(ref))

    def test_later_scaling_directive_wins_at_three_lobby_sizes(self):
        for suffix, expected in (("n2", [4, 8, 6]), ("n4", [8, 8, 12]), ("n2_size-200", [4, 24, 6])):
            ref, got = self.pair(f"ob11-scaling_1000_{suffix}")
            self.assertIn("geometry_only", self.blocked(got))
            self.assertIsNone(_diff(got, ref)["resourcesWithAmounts"])
            self.assertEqual(_diff(got, ref)["projectedResourcesWithAmounts"], {"missing": 0, "extra": 0})
            for doc in (ref, got):
                n = self.counts(doc)
                self.assertEqual([n[x] for x in (65, 66, 102)], expected)
                self.assertFalse(doc["starts"])

    def test_elevation_layers_and_cliff_links_in_editor_exports(self):
        if not (self.root / "probes" / "cl1-default.rms").is_file():
            self.skipTest("needs auxiliary cliff probes listed in docs/maps-validation.md")
        cases = sorted(n for n in HASHES if n.startswith(("cl1-", "e5-", "wc1-", "go3-", "el5-")))
        self.assertEqual(len(cases), 11)
        anchors = segments = blocked = 0
        for name in cases:
            with self.subTest(name=name):
                ref, got = self.pair(name)
                layout = got["scenario"]["map"]
                original = ref["scenario"]["map"]
                self.assertEqual(layout["heights"], original["heights"])
                self.assertEqual(got["terrainIds"], ref["terrainIds"])
                if name.startswith("el5-"):
                    continue
                # Independently verify every 3x3 centre and the complete set
                # of blocking cells. Do not use the generator to decode DE.
                expected = {(int(x//3)*3+1, int(y//3)*3+1) for obj in ref["original"]["objects"]
                            if 264 <= obj["id"] <= 272 for x, y in [obj["pos"]]}
                cells = {(x, y) for y, row in enumerate(original["rows"]) for x, t in enumerate(row)
                         if t == "#"}
                self.assertEqual(cells, {(x, y) for y, row in enumerate(layout["rows"]) for x, t in enumerate(row)
                                         if t == "#"})
                self.assertFalse({"cliff_end", "cliff_orientation", "cliff_overlap"} &
                                 {i["code"] for i in ref["issues"]})
                paths = got["cliffPaths"]
                self.assertEqual({tuple(point) for path in paths for point in path[::3]}, expected)
                self.assertEqual(cells, {tuple(p) for path in paths for p in path})
                for path in paths:
                    self.assertEqual(len(path) % 3, 1)
                    self.assertTrue(all(abs(x-u)+abs(y-v) == 1 for (x, y), (u, v) in zip(path, path[1:])))
                anchors += len(expected)
                segments += sum(i["count"] for i in ref["issues"] if i["code"] == "cliff_link")
                blocked += len(cells)
        self.assertEqual((anchors, segments, blocked), (866, 747, 2360))

    def test_land_boundaries_heights_and_shores_on_editor_exports(self):
        if not (self.root / "probes" / "c3-conf100.rms").is_file():
            self.skipTest("needs additional land experiments in docs/maps-validation.md")
        names = sorted(k for k in HASHES if k.startswith((
            "c1-", "c2-", "c3-", "c4-", "e4-", "e5-", "gt1-", "gt2-", "gt5-",
            "lh1-", "p2-", "t7-", "wc1-")))
        self.assertEqual(len(names), 33)
        for name in names:
            with self.subTest(name=name):
                ref, got = self.pair(name)
                self.assertIn("geometry_only", self.blocked(got))
                self.assertTrue(self.blocked(ref))
                self.assertEqual(got["source"]["size"], 120)
                actual, expected = got["terrainIds"], ref["terrainIds"]
                self.assertEqual(len(actual), len(expected))
                if name.startswith(("e4-", "lh1-", "gt2-", "t7-")):
                    self.assertEqual(got["scenario"]["map"]["heights"], ref["scenario"]["map"]["heights"])
                if name.startswith(("e4-", "lh1-", "gt", "t7-")):
                    delta = sum(a != b for gr, rr in zip(actual, expected, strict=True)
                                for a, b in zip(gr, rr, strict=True))
                    self.assertEqual(delta, 0)
                if name.startswith("c3-"):
                    self.assertEqual(actual, expected)
                    self.assertEqual(Counter(t for row in actual for t in row),
                                     {0: 14332, 6: 25, 10: 9, 14: 9, 32: 25})
                elif name.startswith("p2-"):
                    self.assertTrue(any(i["code"] == "rms_border" for i in got["issues"]))
                    self.assertEqual({t for row in actual for t in row}, {0, 10, 14})
                elif name.startswith(("e4-", "lh1-")):
                    self.assertTrue(any(i["code"] == "rms_land_height" for i in got["issues"]))
                    for doc in (ref, got):
                        self.assertTrue(any(any(row) for row in doc["scenario"]["map"]["heights"]))
                if name.startswith(("c1-", "c2-", "c4-water", "e4-", "e5-", "gt", "lh1-", "t7-", "wc1-")):
                    self.assertIn("terrain_generation", got["source"]["shore"])
                    self.assertGreater(sum(row.count(1) for row in actual), 0)

    def test_extra_connection_exports(self):
        # This is a second opt-in set. Keep the earlier 51-file corpus usable.
        if not (self.root / "probes" / "cn2-size.rms").is_file():
            self.skipTest("needs the additional road and shore probes in docs/maps-validation.md")
        names = sorted(k for k in HASHES if k.startswith(("cn", "k1-", "k10", "k2-", "k3-")))
        self.assertEqual(len(names), 36)
        for name in names:
            with self.subTest(name=name):
                ref, got = self.pair(name)
                self.assertTrue(self.blocked(ref) and self.blocked(got))
                source = got["source"]
                stats = source.get("connections")
                actual, expected = got["terrainIds"], ref["terrainIds"]
                if name.startswith(("cn1-", "cn3", "cn5b-", "cn6", "cn8a-", "cn9-", "k1-")):
                    self.assertEqual(sum(i != j for a, b in zip(actual, expected, strict=True)
                                         for i, j in zip(a, b, strict=True)), 0)
                    self.assertEqual(got["scenario"]["map"]["heights"], ref["scenario"]["map"]["heights"])
                if name.startswith("cn2-"):
                    self.assertEqual(actual, expected)
                    self.assertEqual(stats["routed"], 3)
                    trace = source["landscape"]
                    self.assertEqual(trace["connectionDraws"]-trace["terrainDraws"], 1+4*(48+48+96))
                if name.startswith("cn7e-"):
                    self.assertEqual(actual, expected)
                    self.assertIn("rms_connection_conflict", self.blocked(got))
                    self.assertEqual(stats["routed"], 5)
                if name.startswith("cn5a-"):
                    self.assertEqual(stats, dict(groups=1, routed=3, failed=0))
                if name.startswith("cn5b-"):
                    self.assertEqual(stats, dict(groups=1, routed=1, failed=2))
                    problem, = [i for i in got["issues"] if i["code"] == "rms_no_route"]
                    self.assertEqual(problem["count"], 2)
                    self.assertEqual(len(problem["examples"]), 2)
                if name.startswith(("cn6", "k1-")):
                    self.assertEqual(stats, dict(groups=2, routed=4, failed=0))
                    self.assertEqual(source["accumulateConnections"], name.startswith("cn6b-"))
                if name.startswith("cn7a-"):
                    self.assertEqual(stats["routed"], 2 if name.endswith("t1122") else 0)
                if name.startswith(("cn7d-", "k2-")):
                    conflicts = [i for i in got["issues"] if i["code"] == "rms_connection_conflict"]
                    self.assertEqual(len(conflicts), source["players"])
                    self.assertTrue(all(i["level"] == "block" for i in conflicts))
                if name.startswith("k10"):
                    self.assertEqual(stats["routed"], 15)
                if name.startswith("cn8a-"):
                    self.assertEqual(source["shore"]["connection_generation"], dict(filled=0, beaches=240))
                if name.startswith("cn8b-"):
                    self.assertEqual(sum(row.count(4) for row in expected), 115)
                    self.assertEqual(sum(row.count(4) for row in actual), 115)
                    pairs = Counter((i, j) for a, b in zip(actual, expected, strict=True)
                                    for i, j in zip(a, b, strict=True))
                    self.assertEqual(pairs[4, 4], 115)
                    self.assertEqual(actual, expected)
                    self.assertEqual(got["scenario"]["map"]["rows"], ref["scenario"]["map"]["rows"])
                if name.startswith("cn8c-"):
                    self.assertEqual(sum(row.count(51) for row in expected), 557)
                    self.assertEqual(actual, expected)
                if name.startswith("k3-"):
                    self.assertEqual(actual, expected)
                    self.assertGreater(sum(row.count(2) for row in actual), 0)
                    self.assertNotIn("connections", source)

    def test_connections_and_elevation_report_differences_even_on_incomplete_maps(self):
        for seed in (1000, 1001):
            ref, got = self.pair(f"cn1-path_{seed}_n2")
            roads = [sum(row.count(24) for row in d["terrainIds"]) for d in (ref, got)]
            self.assertEqual(roads, [291, 291])
            self.assertEqual(got["source"]["connectionVersion"], 3)
            self.assertFalse(got["source"]["accumulateConnections"])
            self.assertIn("geometry_only", self.blocked(got))
            # Exact terrain on a no-player probe cannot establish general seed parity.
            freq = Counter((x, y) for a, b in zip(ref["terrainIds"], got["terrainIds"], strict=True)
                           for x, y in zip(a, b, strict=True))
            self.assertEqual(freq[24, 24], 291)
            self.assertEqual(freq[14, 24], 0)
            self.assertEqual(freq[24, 14], 0)
            self.assertEqual(freq[6, 6], 9)
            self.assertEqual(measure(got, ref, profile=self.profile)["comparison"]["terrainIdChanged"], 0)
        ref, got = self.pair("ge3-many_1000_n2_size-240")
        self.assertEqual(measure(got, ref, profile=self.profile)["comparison"]["heightChanged"], 9)
        self.assertIn("geometry_only", self.blocked(got))
