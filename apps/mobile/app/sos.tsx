import { Alert, Linking, Pressable, StyleSheet, Text, View } from 'react-native';
export default function SOS(){
 const call=()=>Alert.alert('Call emergency services?','This will open the phone dialer for 911. The app cannot confirm emergency dispatch.',[
 {text:'Cancel',style:'cancel'},{text:'Open dialer',onPress:()=>Linking.openURL('tel:911').catch(()=>Alert.alert('Dialer unavailable','Use your phone to call 911 directly.'))}]);
 return <View style={s.root}><Text style={s.title}>Emergency assistance · USA</Text><Text style={s.text}>If you are in immediate danger, call 911 when possible.</Text><Text style={s.text}>This app does not automatically contact 911, send an SOS, or track your location. Text-to-911 availability varies by area.</Text><Text style={s.text}>Last known location: Not collected</Text><Pressable accessibilityRole="button" onPress={call} style={s.button}><Text style={s.buttonText}>Open 911 dialer</Text></Pressable></View>;
}
const s=StyleSheet.create({root:{flex:1,padding:24,backgroundColor:'#081522'},title:{color:'#fff',fontSize:25,fontWeight:'700',marginBottom:20},text:{color:'#fff',fontSize:17,marginBottom:18,lineHeight:25},button:{backgroundColor:'#b32632',padding:18,borderRadius:10},buttonText:{color:'#fff',textAlign:'center',fontSize:20,fontWeight:'700'}});
